"""
ArchX3D — Project API
=====================
Backend for the generation wizard: create a project, attach a DXF and any
number of reference images, run analysis, review the result, apply edits, and
generate.

Job model
---------
Analysis takes tens of seconds cold, so it runs on a background thread and the
client polls. This is an **in-process** registry, not a durable queue: jobs are
lost on restart and it does not span workers. That is the right size for a
local desktop tool, and the seam is deliberate — `JobRegistry` is the only
thing a Celery/Redis backend would need to replace.

What survives a restart is the *project*: its manifest records the outcome of
the last job (``last_job``), every job writes into a private working directory
and only promotes its results into the project when it succeeds, and a project
runs one job at a time. So a crash, a cancellation or a failed rebuild leaves
the project exactly as the last successful job left it.

Mounted by ``server.py``; kept in its own module so the FastAPI surface stays
readable and this logic stays testable without an HTTP client.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import limits
from app_paths import CODE_ROOT, DATA_ROOT, code_path, data_path
from atomic_io import replace as _replace, write_json
from child_process import child_command, kill_process_tree, quiet_spawn_kwargs

#: Where main.py and the pipeline scripts live (read-only inside a bundle).
BASE_DIR = CODE_ROOT
MODULES_DIR = code_path("modules")
#: Where projects are written, which must outlive the process.
PROJECTS_DIR = data_path("projects")
#: The repo-level data/ and output/ that main.py reads and writes.
DATA_DIR = data_path("data")
OUTPUT_DIR = data_path("output")

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

#: Ceiling on a single upload, so a stray file cannot exhaust the disk.
MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_DXF_BYTES = 120 * 1024 * 1024
MAX_IMAGES_PER_PROJECT = 12


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


#: Statuses after which a job emits nothing further.
TERMINAL_STATUSES = ("COMPLETED", "FAILED", "READY_FOR_REVIEW", "CANCELLED")

#: Finished jobs kept for polling and replay before the oldest are dropped.
#: Each one holds its whole event log, so an app left open for a week of
#: builds would otherwise grow without bound.
MAX_FINISHED_JOBS = 200


class ProjectBusyError(RuntimeError):
    """The project already has a job running. A 409, not a 400."""


class ReviewEditedError(RuntimeError):
    """Analysing again would replace a review the user has edited."""


class JobCancelled(Exception):
    """Raised inside a job's thread when the user cancelled it."""


@dataclass
class Job:
    id: str
    project_id: str
    kind: str  # analyse | generate
    status: str = "QUEUED"
    message: str = ""
    #: Ordered log, consumed by the progress UI.
    events: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None
    #: Structured output the job wants to hand back, e.g. the pre-build
    #: validation report. Kept apart from ``events``, which is a human log.
    result: Dict[str, Any] = field(default_factory=dict)
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    #: Set by ``cancel_job``; the job's thread checks it between stages and
    #: while a child process runs.
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    #: The child process currently running for this job, if any.
    process: Any = field(default=None, repr=False)

    @property
    def finished(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def emit(self, status: str, message: str) -> None:
        self.status = status
        self.message = message
        self.events.append({"status": status, "message": message, "at": time.time()})

    def check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise JobCancelled()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.id,
            "project_id": self.project_id,
            "kind": self.kind,
            "status": self.status,
            "message": self.message,
            "events": self.events,
            "error": self.error,
            "result": self.result,
            "elapsed_s": round((self.finished_at or time.time()) - self.started_at, 1),
        }


class JobRegistry:
    """Thread-safe in-memory job store."""

    def __init__(self) -> None:
        self._jobs: Dict[str, Job] = {}
        self._lock = threading.Lock()

    def create(self, project_id: str, kind: str) -> Job:
        """Register a new job, refusing if the project already has one running.

        The check and the insert happen under one lock. Two requests arriving
        together — a double-clicked Generate, a second tab — would otherwise
        both pass the check and both start, writing the same project's files
        from two threads.
        """
        job = Job(id=uuid.uuid4().hex[:12], project_id=project_id, kind=kind)
        job.emit("QUEUED", "Waiting to start")
        with self._lock:
            for other in self._jobs.values():
                if other.project_id == project_id and not other.finished:
                    raise ProjectBusyError(
                        "this project is already running a job (%s, %s); wait for it "
                        "to finish or cancel it" % (other.kind, other.status.lower()))
            self._jobs[job.id] = job
            self._prune()
        return job

    def _prune(self) -> None:
        finished = [j for j in self._jobs.values() if j.finished]
        if len(finished) <= MAX_FINISHED_JOBS:
            return
        finished.sort(key=lambda j: j.finished_at or j.started_at)
        for job in finished[: len(finished) - MAX_FINISHED_JOBS]:
            self._jobs.pop(job.id, None)

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def for_project(self, project_id: str) -> List[Job]:
        with self._lock:
            return [j for j in self._jobs.values() if j.project_id == project_id]

    def active_for(self, project_id: str) -> Optional[Job]:
        with self._lock:
            for job in self._jobs.values():
                if job.project_id == project_id and not job.finished:
                    return job
        return None


JOBS = JobRegistry()


def project_for_job(job_id: str) -> Optional[str]:
    """The project a job belongs to, including a job from before a restart.

    A running or recent job is in the registry. One from an earlier run of
    the app is found through the manifest that recorded it as its last job —
    a scan of the projects directory, which is a few dozen small files.
    """
    job = JOBS.get(job_id)
    if job is not None:
        return job.project_id or None
    if not job_id or not os.path.isdir(PROJECTS_DIR):
        return None
    for entry in os.scandir(PROJECTS_DIR):
        if not entry.is_dir():
            continue
        try:
            manifest = load_manifest(entry.name)
        except (OSError, ValueError):
            continue
        if (manifest.get("last_job") or {}).get("job_id") == job_id:
            return manifest.get("project_id") or entry.name
    return None


def cancel_job(job_id: str) -> Optional[Job]:
    """Ask a running job to stop. Returns the job, or ``None`` if unknown.

    Cancelling is a request: the flag is set and the job's child process tree
    (main.py and the Blender it started) is killed, and the job's own thread
    then records ``CANCELLED`` and cleans up its working directory. A job that
    has already finished is returned unchanged.
    """
    job = JOBS.get(job_id)
    if job is None or job.finished:
        return job
    job.cancel_event.set()
    kill_process_tree(job.process)
    return job


#: One Blender build at a time. Builds no longer share any files — each runs
#: in its own working directory (see ``_run_generation``) — so this is not what
#: keeps them from corrupting each other. It is a queue: Blender uses every
#: core and gigabytes of memory, and three projects building at once on a
#: laptop finish later than the same three in a row. The one-shot endpoint in
#: server.py takes it too, because that pipeline *does* still write the shared
#: ``data/`` and ``output/``.
_GENERATION_LOCK = threading.Lock()


def _acquire_build_slot(job: Job) -> None:
    """Wait for the build queue, staying cancellable while waiting."""
    announced = False
    while not _GENERATION_LOCK.acquire(timeout=0.5):
        job.check_cancelled()
        if not announced:
            announced = True
            job.emit(job.status, "Waiting for another build to finish...")
    try:
        job.check_cancelled()
    except JobCancelled:
        _GENERATION_LOCK.release()
        raise


def _run_child(job: Job, command: List[str], *, cwd: str, timeout: float,
               env: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
    """Run one pipeline stage for ``job``; cancellable, and killed as a tree.

    ``subprocess.run(timeout=)`` could not be interrupted, and on timeout it
    killed only the direct child — leaving the Blender that child had started
    running on its own. This polls, so a cancel request or the deadline ends
    the whole tree within half a second.
    """
    spawn: Dict[str, Any] = dict(quiet_spawn_kwargs())
    if os.name != "nt":  # pragma: no cover - POSIX only
        spawn["start_new_session"] = True
    process = subprocess.Popen(
        command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", **spawn,
    )
    job.process = process
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                stdout, stderr = process.communicate(timeout=0.5)
                return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
            except subprocess.TimeoutExpired:
                cancelled = job.cancel_event.is_set()
                if not cancelled and time.monotonic() < deadline:
                    continue
                kill_process_tree(process)
                try:
                    process.communicate(timeout=10)
                except Exception:  # noqa: BLE001 - the tree is dead either way
                    pass
                if cancelled:
                    raise JobCancelled()
                raise subprocess.TimeoutExpired(command, timeout)
    finally:
        job.process = None


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


def project_dir(project_id: str) -> str:
    return os.path.join(PROJECTS_DIR, project_id)


def _safe_project_id(project_id: str) -> str:
    """Reject anything that could escape the projects directory."""
    cleaned = "".join(c for c in project_id if c.isalnum() or c in "-_")
    if not cleaned or cleaned != project_id:
        raise ValueError("invalid project id")
    return cleaned


#: Windows refuses these as file names whatever the extension.
_RESERVED_NAMES = {"con", "prn", "aux", "nul",
                   *("com%d" % i for i in range(1, 10)),
                   *("lpt%d" % i for i in range(1, 10))}


def _safe_filename(filename: str, fallback: str) -> str:
    """A client-supplied file name reduced to something safe to store.

    Only the last path component is used — with both separators normalised,
    because a Windows browser may send ``C:\\plans\\a.dxf`` to a server whose
    ``os.path.basename`` only understands ``/`` — and only filename-safe
    characters of that. Letters and digits of any script are kept, so a plan
    named in Hindi or Chinese keeps its name.
    """
    base = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    # Letters, digits and combining marks: without the marks, the vowel signs
    # of Devanagari, Thai or Arabic are stripped and the name becomes noise.
    cleaned = "".join(
        c if (unicodedata.category(c)[0] in "LNM" or c in "-_.") else "_" for c in base)
    cleaned = re.sub(r"_{2,}", "_", cleaned).strip("._ ")
    stem, extension = os.path.splitext(cleaned)
    if not stem or stem.lower() in _RESERVED_NAMES:
        fallback_stem = os.path.splitext(fallback)[0]
        cleaned = fallback_stem + (extension or os.path.splitext(fallback)[1])
    return cleaned[:120]


_MANIFEST_LOCKS: Dict[str, threading.RLock] = {}
_MANIFEST_LOCKS_GUARD = threading.Lock()


def _manifest_lock(project_id: str) -> threading.RLock:
    """One lock per project, for read-modify-write of its manifest.

    An image upload and the end of an analysis both load the manifest, change
    a field and write it back. Unserialised, whichever wrote last silently
    undid the other.
    """
    with _MANIFEST_LOCKS_GUARD:
        lock = _MANIFEST_LOCKS.get(project_id)
        if lock is None:
            lock = _MANIFEST_LOCKS[project_id] = threading.RLock()
        return lock


def create_project() -> Dict[str, Any]:
    project_id = uuid.uuid4().hex[:12]
    root = project_dir(project_id)
    os.makedirs(os.path.join(root, "images"), exist_ok=True)
    os.makedirs(os.path.join(root, "data"), exist_ok=True)
    os.makedirs(os.path.join(root, "output"), exist_ok=True)

    manifest = {
        "project_id": project_id,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "dxf": None,
        "images": [],
        "stage": "created",
    }
    _write_manifest(project_id, manifest)
    return manifest


def load_manifest(project_id: str) -> Dict[str, Any]:
    project_id = _safe_project_id(project_id)
    path = os.path.join(project_dir(project_id), "manifest.json")
    if not os.path.exists(path):
        raise FileNotFoundError(f"project {project_id} not found")
    with open(path, "r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    if not isinstance(manifest, dict):
        raise ValueError(f"project {project_id} has a damaged manifest")
    return manifest


def _write_manifest(project_id: str, manifest: Dict[str, Any]) -> None:
    """Write the manifest so that it is always either the old or the new one.

    Written beside the real file and moved over it. Opening the manifest for
    writing truncates it first, so an app closed (or a machine powered off)
    in that instant left an empty file — and a project with an unreadable
    manifest is a project the dashboard can no longer open.
    """
    write_json(os.path.join(project_dir(project_id), "manifest.json"), manifest)


def update_manifest(project_id: str, change: Callable[[Dict[str, Any]], None]) -> Dict[str, Any]:
    """Load, change and save a project's manifest as one step."""
    with _manifest_lock(project_id):
        manifest = load_manifest(project_id)
        change(manifest)
        _write_manifest(project_id, manifest)
        return manifest


def _refuse_while_busy(project_id: str, action: str, kinds=("analyse", "generate")) -> None:
    """Raise if a job is using the files ``action`` would change.

    Call it holding the project's lock. Jobs are registered under the same
    lock, so none can start between this check and the write it protects.
    """
    active = JOBS.active_for(project_id)
    if active is not None and active.kind in kinds:
        raise ProjectBusyError(
            "%s cannot be changed while this project is being %s. Wait for it to "
            "finish, or cancel it, and try again."
            % (action, "analysed" if active.kind == "analyse" else "built"))


def describe_project(project_id: str) -> Dict[str, Any]:
    """The manifest plus what only the running server can say about it.

    ``location`` is where the project's files are on this machine, so the app
    can tell the user where their model was saved. ``active_job`` lets a page
    opened mid-build (or a second window) pick the running job back up.
    None of it is stored: it is derived every time.
    """
    manifest = load_manifest(project_id)
    root = project_dir(manifest.get("project_id") or project_id)
    output = os.path.join(root, "output")
    manifest["location"] = root
    manifest["has_model"] = os.path.isfile(os.path.join(output, "model.glb"))
    manifest["files"] = [
        {"name": name, "bytes": os.path.getsize(os.path.join(output, name))}
        for name in ("model.glb", "scene.blend", "walkthrough.mp4")
        if os.path.isfile(os.path.join(output, name))
    ]
    active = JOBS.active_for(project_id)
    manifest["active_job"] = active.to_dict() if active else None
    manifest["review_edited"] = _review_edited(project_id, manifest)
    manifest["drawings_changed"] = drawings_changed(project_id, manifest)
    # Both are local timestamps of the same form, so they compare as text.
    manifest["model_outdated"] = bool(
        manifest["has_model"] and manifest.get("generated_at")
        and (manifest.get("review_edited_at") or "") > manifest["generated_at"])
    previous = _read_json(os.path.join(root, "data", PREVIOUS_REVIEW, "about.json"))
    manifest["previous_review"] = (
        {"saved_at": previous.get("saved_at")} if previous else None)
    return with_drawings(manifest)


def rename_project(project_id: str, name: str) -> Dict[str, Any]:
    """Give the project a name of the user's choosing.

    Stored in the manifest, so it belongs to the project rather than to the
    browser profile that happened to type it.
    """
    if not isinstance(name, str):
        raise ValueError("the project name must be text")
    cleaned = " ".join(name.split())[:80]
    if not cleaned:
        raise ValueError("the project name cannot be empty")

    def change(manifest: Dict[str, Any]) -> None:
        manifest["name"] = cleaned

    update_manifest(project_id, change)
    return describe_project(project_id)


def _last_part(filename: Optional[str]) -> str:
    return (filename or "").replace("\\", "/").rsplit("/", 1)[-1]


def _store_drawing(project_id: str, filename: str, contents: bytes,
                   keep_others: bool = False) -> Dict[str, Any]:
    """Check one uploaded drawing and write it into the project's folder.

    ``keep_others`` finds it a free name beside the project's other drawings.
    Returns what the manifest records about it.
    """
    extension = os.path.splitext(filename or "")[1].lower()
    if extension not in (".dxf", ".dwg"):
        raise ValueError("only .dxf or .dwg files are accepted as the floor plan")
    if len(contents) > MAX_DXF_BYTES:
        raise ValueError(f"the drawing exceeds the {MAX_DXF_BYTES // (1024*1024)} MB limit")
    if not contents:
        raise ValueError("the uploaded drawing is empty")

    safe_name = _safe_filename(filename, "plan" + extension)
    if os.path.splitext(safe_name)[1].lower() != extension:
        safe_name = "plan" + extension
    if keep_others:
        stem, number = os.path.splitext(safe_name)[0], 1
        while any(os.path.exists(os.path.join(project_dir(project_id), taken))
                  for taken in (safe_name, os.path.splitext(safe_name)[0] + ".converted.dxf")):
            number += 1
            safe_name = "%s_%d%s" % (stem, number, extension)
    path = os.path.join(project_dir(project_id), safe_name)
    with open(path, "wb") as fh:
        fh.write(contents)

    from cad import dwg as cad_dwg

    version = cad_dwg.dwg_version(path)
    if version:
        converted_name = os.path.splitext(safe_name)[0] + ".converted.dxf"
        converter = cad_dwg.find_converter()
        try:
            cad_dwg.convert_to_dxf(
                path, os.path.join(project_dir(project_id), converted_name),
                converter=converter)
        except cad_dwg.DwgConversionError as exc:
            os.remove(path)
            raise ValueError(str(exc)) from exc
        entry = {
            "filename": converted_name,
            "bytes": os.path.getsize(os.path.join(project_dir(project_id), converted_name)),
            "source": {"filename": safe_name, "bytes": len(contents), "format": "dwg",
                       "version": version, "converter": converter.kind if converter else None},
        }
    else:
        # Named .dwg but not a DWG is most often a DXF saved with the wrong
        # extension; it is stored as-is and the reconstruction says if it is
        # neither.
        entry = {"filename": safe_name, "bytes": len(contents)}
    return entry


def attach_dxf(project_id: str, filename: str, contents: bytes) -> Dict[str, Any]:
    """Store the project's floor plan, for a project with one drawing.

    A building issued as one file per floor goes through
    :func:`attach_drawings`.

    A ``.dwg`` is converted to DXF here, at upload, rather than at analysis:
    a user with no converter installed learns so immediately, with the fix,
    instead of after waiting for a job to fail. The original is kept beside
    the converted file and recorded under ``dxf.source``; everything
    downstream reads ``dxf.filename`` and never needs to know.
    """
    load_manifest(project_id)  # 404 before anything is written

    entry = _store_drawing(project_id, filename, contents)

    def change(manifest: Dict[str, Any]) -> None:
        manifest["dxf"] = entry
        manifest.pop("drawings", None)
        manifest["stage"] = "dxf_uploaded"
        # What the user would call this project until they name it themselves.
        manifest.setdefault("name", os.path.splitext(_last_part(filename))[0][:80]
                            or "Untitled plan")

    return update_manifest(project_id, change)


#: Ceiling on the drawings of one building, and on their size together.
MAX_DRAWINGS_BYTES = 480 * 1024 * 1024


def attach_drawings(project_id: str, uploads: List[tuple]) -> Dict[str, Any]:
    """Add the floors of a building issued as one drawing per floor.

    ``uploads`` yields ``(filename, bytes)``, with ``None`` for a file too large
    to have been read. Each file is stored as it
    came and read once on its own, so that the answer says what every file
    turned out to be: which floor, in which unit, how large, or why it is not a
    floor plan. A file that cannot be stored at all is reported under
    ``rejected`` and the others are kept.

    A project with one drawing keeps exactly the shape it always had, with only
    ``dxf`` in its manifest; ``drawings`` appears with the second.
    """
    project_id = _safe_project_id(project_id)
    from recon import multifile

    with _manifest_lock(project_id):
        _refuse_while_busy(project_id, "The drawings")
        manifest = load_manifest(project_id)
        root = project_dir(project_id)
        drawings = [dict(d) for d in manifest.get("drawings") or []]
        if not drawings and manifest.get("dxf"):
            first = dict(manifest["dxf"])
            first["name"] = (first.get("source") or first)["filename"]
            drawings = [first]
        accepted, rejected = [], []
        for filename, contents in uploads:
            shown = _last_part(filename) or "plan.dxf"
            if len(drawings) >= multifile.MAX_DRAWINGS:
                rejected.append({"filename": shown, "reason":
                                 "a building can have at most %d drawings"
                                 % multifile.MAX_DRAWINGS})
                continue
            if contents is None:
                rejected.append({"filename": shown, "reason": "larger than %d MB"
                                 % (MAX_DXF_BYTES // (1024 * 1024))})
                continue
            if sum(d.get("bytes", 0) for d in drawings) + len(contents) > MAX_DRAWINGS_BYTES:
                rejected.append({"filename": shown, "reason":
                                 "the drawings together exceed the %d MB limit"
                                 % (MAX_DRAWINGS_BYTES // (1024 * 1024))})
                continue
            try:
                entry = _store_drawing(project_id, shown, contents, keep_others=True)
            except ValueError as exc:
                rejected.append({"filename": shown, "reason": str(exc)})
                continue
            entry["name"] = shown[:120]
            drawings.append(entry)
            accepted.append({"filename": entry["filename"], "bytes": entry["bytes"]})
        if not accepted:
            return {"manifest": with_drawings(manifest), "accepted": accepted,
                    "rejected": rejected}
        if len(drawings) > 1:
            for entry in drawings:
                if "found" not in entry:
                    entry["found"] = multifile.inspect(
                        os.path.join(root, entry["filename"]), name=entry["name"]).as_dict()
        manifest = _save_drawings(project_id, drawings)
    return {"manifest": with_drawings(manifest), "accepted": accepted, "rejected": rejected}


def set_drawings(project_id: str, rows: Any) -> Dict[str, Any]:
    """Which drawings the building has, and which floor each is.

    ``rows`` is every drawing to keep, bottom floor first:
    ``{"filename", "floors": [1.0] | null, "include": true | false | null}``.
    A drawing that is not listed is removed. ``floors`` is what the user chose,
    more than one when one plan stands for several storeys, and ``null`` leaves
    it to the drawing; likewise ``include`` for a file that does not look like
    a floor plan.
    """
    project_id = _safe_project_id(project_id)
    from recon import multifile

    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise ValueError("send the drawings to keep, at least one, as a list")
    with _manifest_lock(project_id):
        _refuse_while_busy(project_id, "The drawings")
        manifest = load_manifest(project_id)
        known = {d["filename"]: d for d in
                 manifest.get("drawings") or ([manifest["dxf"]] if manifest.get("dxf") else [])}
        names = [r.get("filename") for r in rows]
        if len(set(map(str, names))) != len(names) or any(n not in known for n in names):
            raise ValueError("the list names a drawing this project does not have, or one twice")
        drawings = []
        for row in rows:
            entry = dict(known[row["filename"]])
            floors, include = row.get("floors"), row.get("include")
            if floors is not None and not (
                    isinstance(floors, list) and 0 < len(floors) <= 170
                    and len(set(map(str, floors))) == len(floors)
                    and all(multifile.is_floor(k) for k in floors)):
                raise ValueError("a drawing's floors must be a list of storey numbers, "
                                 "with 0 for the ground floor")
            if include not in (None, True, False):
                raise ValueError("'include' must be true, false or null")
            if floors is not None:
                try:
                    multifile.floors_title(floors)
                except ValueError as exc:
                    raise ValueError(str(exc)) from exc
            for key, value in (("floors", floors), ("include", include)):
                entry.pop(key, None)
                if value is not None:
                    entry[key] = value
            drawings.append(entry)
        removed = [d for n, d in known.items() if n not in names]
        return with_drawings(_save_drawings(project_id, drawings, removed))


def _save_drawings(project_id: str, drawings: List[Dict[str, Any]],
                   removed: List[Dict[str, Any]] = ()) -> Dict[str, Any]:
    def change(manifest: Dict[str, Any]) -> None:
        if manifest.get("stage") in ("analysed", "generated"):
            # A review from before this was recorded: it had the one drawing.
            manifest.setdefault("analysed_dxf", manifest.get("dxf"))
        if len(drawings) > 1:
            manifest["drawings"] = drawings
        else:
            manifest.pop("drawings", None)
        # What everything that shows or opens "the drawing" goes on reading.
        first = drawings[0]
        if len(drawings) > 1:
            settled = [e for e in _settled(project_id, drawings) if e.status == "used"]
            if settled:
                first = next(d for d in drawings
                             if d["filename"] == os.path.basename(settled[0].path))
        manifest["dxf"] = {k: first[k] for k in ("filename", "bytes", "source") if k in first}
        if manifest.get("stage") in (None, "created"):
            manifest["stage"] = "dxf_uploaded"
        if "name" not in manifest:
            manifest["name"] = (
                "Building from %d drawings" % len(drawings) if len(drawings) > 1 else
                os.path.splitext(first.get("name") or first["filename"])[0][:80])
        # Their files go only once no review that can come back is built on them.
        if removed:
            manifest["removed_drawings"] = [
                {k: d[k] for k in ("filename", "source") if k in d}
                for d in [*(manifest.get("removed_drawings") or []), *removed]]

    manifest = update_manifest(project_id, change)
    return _prune_drawings(project_id) if removed else manifest


def _prune_drawings(project_id: str) -> Dict[str, Any]:
    """Delete removed drawings that neither the review nor the kept one uses."""
    root = project_dir(project_id)
    about = _read_json(os.path.join(root, "data", PREVIOUS_REVIEW, "about.json")) or {}

    def change(manifest: Dict[str, Any]) -> None:
        needed = {(d or {}).get("filename") for d in (
            manifest.get("dxf"), manifest.get("analysed_dxf"), about.get("dxf"),
            *(manifest.get("drawings") or []), *(manifest.get("analysed_drawings") or []),
            *(about.get("drawings") or []))}
        waiting = []
        for d in manifest.get("removed_drawings") or []:
            if d["filename"] in needed:
                waiting.append(d)
                continue
            for name in (d["filename"], (d.get("source") or {}).get("filename")):
                if name and os.path.basename(name) == name:
                    _remove_quietly(os.path.join(root, name))
        manifest.pop("removed_drawings", None)
        if waiting:
            manifest["removed_drawings"] = waiting

    return update_manifest(project_id, change)


def _settled(project_id: str, drawings: List[Dict[str, Any]]) -> list:
    """The drawings with their floors worked out, bottom floor first."""
    from recon import multifile

    root = project_dir(project_id)
    return multifile.settle([
        multifile.Entry(path=os.path.join(root, d["filename"]),
                        name=d.get("name") or d["filename"],
                        found=multifile.Found.from_dict(d.get("found") or {}),
                        floors=d.get("floors"), include=d.get("include"))
        for d in drawings])


def _drawing_plan(project_id: str, manifest: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """The files to build from and their floors, or ``None`` for one drawing.

    Raises :class:`ValueError`, saying what to do, when the set is not a
    building yet.
    """
    if not manifest.get("drawings"):
        return None
    from recon import multifile

    entries = _settled(project_id, manifest["drawings"])
    problems = multifile.problems(entries)
    if problems:
        raise ValueError(" ".join(problems))
    return [sheet.as_dict() for sheet in multifile.sheets(entries)]


def with_drawings(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """A manifest for the client: each drawing beside what is made of it."""
    if not manifest.get("drawings"):
        return manifest
    from recon import multifile

    project_id = manifest["project_id"]
    out = dict(manifest)
    by_name = {d["filename"]: d for d in manifest["drawings"]}
    rows = []
    for entry in _settled(project_id, manifest["drawings"]):
        stored = by_name[os.path.basename(entry.path)]
        found = entry.found
        rows.append({
            "filename": stored["filename"], "name": entry.name, "bytes": stored.get("bytes", 0),
            "unit": found.unit or None, "size": list(found.size), "rooms": found.rooms,
            "kind": found.kind, "chosen": stored.get("floors") is not None,
            "include": stored.get("include"), **entry.as_dict()})
    out["drawings"] = rows
    out["drawings_can_repeat"] = multifile.ST is not None
    out["drawings_ready"] = all(r["status"] != "problem" for r in rows) and \
        any(r["status"] == "used" for r in rows)
    return out


def drawings_changed(project_id: str, manifest: Dict[str, Any]) -> bool:
    """Whether the review was made from other drawings than the project has now."""
    if manifest.get("stage") not in ("analysed", "generated"):
        return False
    analysed = (manifest.get("analysis_options") or {}).get("drawings")
    if analysed is None and not manifest.get("drawings"):
        before, now = manifest.get("analysed_dxf"), manifest.get("dxf") or {}
        return bool(before) and before.get("filename") != now.get("filename")
    try:
        return analysed != _drawing_plan(project_id, manifest)
    except ValueError:
        return True


def attach_images(project_id: str, uploads: List[tuple]) -> Dict[str, Any]:
    """Add reference images. Called once per multi-select or drop.

    ``uploads`` is a list of ``(filename, bytes)``. Rejected files are reported
    rather than silently skipped, so the UI can tell the user which and why.
    """
    with _manifest_lock(project_id):
        _refuse_while_busy(project_id, "The photographs", kinds=("analyse",))
        return _attach_images_locked(project_id, uploads)


def _attach_images_locked(project_id: str, uploads: List[tuple]) -> Dict[str, Any]:
    manifest = load_manifest(project_id)
    images_dir = os.path.join(project_dir(project_id), "images")
    os.makedirs(images_dir, exist_ok=True)
    accepted: List[Dict[str, Any]] = []
    rejected: List[Dict[str, str]] = []

    existing = {i["filename"] for i in manifest.get("images", [])}

    for filename, contents in uploads:
        base = _safe_filename(filename, "image.jpg")
        extension = os.path.splitext(base)[1].lower()

        if extension not in ALLOWED_IMAGE_EXTENSIONS:
            rejected.append({"filename": base, "reason": f"unsupported type {extension or '?'}"})
            continue
        if len(contents) > MAX_IMAGE_BYTES:
            rejected.append({"filename": base, "reason": "larger than 25 MB"})
            continue
        if not contents:
            rejected.append({"filename": base, "reason": "file is empty"})
            continue
        if len(existing) + len(accepted) >= MAX_IMAGES_PER_PROJECT:
            rejected.append({"filename": base, "reason":
                             f"project limit of {MAX_IMAGES_PER_PROJECT} images reached"})
            continue

        # De-duplicate names so two "render.jpg" uploads do not overwrite.
        name = base
        counter = 1
        while name in existing or os.path.exists(os.path.join(images_dir, name)):
            stem, ext = os.path.splitext(base)
            name = f"{stem}_{counter}{ext}"
            counter += 1

        with open(os.path.join(images_dir, name), "wb") as fh:
            fh.write(contents)
        accepted.append({"filename": name, "bytes": len(contents)})
        existing.add(name)

    manifest.setdefault("images", []).extend(accepted)
    if accepted:
        manifest["stage"] = "images_uploaded"
    _write_manifest(project_id, manifest)

    return {"manifest": manifest, "accepted": accepted, "rejected": rejected}


def remove_image(project_id: str, filename: str) -> Dict[str, Any]:
    safe = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]

    def change(manifest: Dict[str, Any]) -> None:
        # Only a file this project recorded can be removed: the name is not
        # used to reach the disk unless the manifest already lists it.
        if any(i.get("filename") == safe for i in manifest.get("images", [])):
            path = os.path.join(project_dir(project_id), "images", safe)
            if os.path.isfile(path):
                os.remove(path)
        manifest["images"] = [i for i in manifest.get("images", []) if i.get("filename") != safe]

    with _manifest_lock(project_id):
        _refuse_while_busy(project_id, "The photographs", kinds=("analyse",))
        return update_manifest(project_id, change)


def delete_project(project_id: str) -> None:
    """Permanently remove a project and everything in its folder.

    Refused while the project has a job running — the job's thread and its
    Blender are writing into the folder — and reported if anything could not
    be removed, rather than leaving half a project that no longer lists.
    """
    project_id = _safe_project_id(project_id)
    root = project_dir(project_id)
    if not os.path.isdir(root):
        raise FileNotFoundError(f"project {project_id} not found")
    if JOBS.active_for(project_id) is not None:
        raise ProjectBusyError("this project has a job running; cancel it before deleting")

    # The manifest goes last. If a file is held open (a model still loading in
    # the viewer) the delete stops short, and a folder that still has its
    # manifest is still a project the user can see and delete again.
    manifest_path = os.path.join(root, "manifest.json")
    for entry in os.listdir(root):
        path = os.path.join(root, entry)
        if path == manifest_path:
            continue
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.remove(path)
            except OSError:
                pass
    leftovers = [e for e in os.listdir(root) if e != "manifest.json"]
    if leftovers:
        raise OSError(
            "the project could not be fully deleted because a file is in use (%s). "
            "Close any viewer showing it and try again." % ", ".join(sorted(leftovers)[:3]))
    if os.path.exists(manifest_path):
        os.remove(manifest_path)
    shutil.rmtree(root, ignore_errors=True)
    with _MANIFEST_LOCKS_GUARD:
        _MANIFEST_LOCKS.pop(project_id, None)


def list_projects() -> Dict[str, Any]:
    """Every project on disk, newest first — the authoritative project index.

    The dashboard used to know about a project only if this browser had created
    it and still remembered doing so (``localStorage``). Clearing the WebView's
    data, or a renewed WebView2 profile, left every project folder intact on
    disk and unreachable from the app. The projects directory is the truth; this
    reads it.

    A folder whose manifest cannot be read is reported under ``unreadable``
    rather than dropped: a user whose project vanished from the list deserves to
    know that its folder is still there and why it was not shown.
    """
    projects: List[Dict[str, Any]] = []
    unreadable: List[Dict[str, str]] = []
    if not os.path.isdir(PROJECTS_DIR):
        return {"projects": projects, "unreadable": unreadable}

    for entry in os.scandir(PROJECTS_DIR):
        if not entry.is_dir():
            continue
        try:
            project_id = _safe_project_id(entry.name)
        except ValueError:
            continue
        manifest_path = os.path.join(entry.path, "manifest.json")
        if not os.path.exists(manifest_path):
            continue
        try:
            manifest = load_manifest(project_id)
        except (OSError, ValueError) as exc:  # JSONDecodeError is a ValueError
            unreadable.append({"project_id": project_id, "reason": str(exc)[:200]})
            continue
        if manifest.get("project_id") != project_id:
            unreadable.append({"project_id": project_id,
                               "reason": "manifest names a different project"})
            continue
        model = os.path.join(entry.path, "output", "model.glb")
        manifest["has_model"] = os.path.isfile(model)
        # Enough for the dashboard to show a project as busy and link to the
        # job's progress; the full job is one request away.
        active = JOBS.active_for(project_id)
        manifest["active_job"] = (
            {"job_id": active.id, "kind": active.kind, "status": active.status}
            if active else None)
        manifest["updated_at"] = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.localtime(os.path.getmtime(manifest_path)))
        projects.append(manifest)

    projects.sort(key=lambda m: str(m.get("created_at") or ""), reverse=True)
    return {"projects": projects, "unreadable": unreadable}


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------


def check_storeys(value: Any) -> None:
    """Refuse a floor order that is not lists of distinct plan ids."""
    if not isinstance(value, list) or len(value) > 500 or not all(
            isinstance(g, list) and g and len(g) <= 500
            and all(isinstance(i, str) and re.fullmatch(r"s\d{1,5}", i) for i in g)
            for g in value):
        raise ValueError("option 'storeys' must be a list of buildings, each a list of plan ids")
    named = [i for g in value for i in g]
    if len(named) != len(set(named)):
        raise ValueError("option 'storeys' names a plan more than once")


def _check_options(options: Dict[str, Any]) -> Dict[str, Any]:
    """Refuse malformed options up front, as a 400, not as a failed job.

    Before this, ``{"wall_height": "tall"}`` was accepted, queued, and failed
    minutes later inside the job with "could not convert string to float".
    """
    if not isinstance(options, dict):
        raise ValueError("options must be a JSON object")
    for key, lo, hi in (("wall_height", 1.5, 20.0), ("scale", 1e-9, 1e6)):
        value = options.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not (lo <= value <= hi):
            raise ValueError(f"option {key!r} must be a number between {lo:g} and {hi:g}, not {value!r}")
    for key in ("skip_render", "single_room", "use_ai"):
        if key in options and not isinstance(options[key], bool):
            raise ValueError(f"option {key!r} must be true or false")
    if options.get("storeys") is not None:
        check_storeys(options["storeys"])
    if "model" in options and not isinstance(options["model"], str):
        raise ValueError("option 'model' must be a string")
    return options


def _configured_wall_height() -> float:
    """``wall_height`` from config.json — the height main.py will build with.

    Analysis and generation must agree on it: the analysis used to assume
    2.7 m for the reconstruction and 3.0 m for furnishing while the build
    used config.json's value, three answers for one storey.
    """
    try:
        with open(code_path("config.json"), "r", encoding="utf-8") as fh:
            value = float(json.load(fh).get("wall_height", 3.0))
    except (OSError, ValueError, TypeError, AttributeError):
        return 3.0
    return value if 1.5 <= value <= 20.0 else 3.0


def start_analysis(project_id: str, options: Optional[Dict[str, Any]] = None) -> Job:
    """Kick off extraction + vision analysis on a background thread."""
    options = dict(_check_options(options or {}))
    manifest = load_manifest(project_id)
    if not manifest.get("dxf"):
        raise ValueError("upload a DXF floor plan first")
    # Never taken from the caller: it names files.
    options.pop("drawings", None)
    plan = _drawing_plan(project_id, manifest)
    if plan:
        options["drawings"] = plan
    options.setdefault("wall_height", _configured_wall_height())

    # Under the project's lock, so that an edit being saved is finished (and
    # counted) before the job exists, and none can begin once it does.
    with _manifest_lock(project_id):
        if options.get("replace_edits") is not True and _review_edited(
                project_id, load_manifest(project_id)):
            raise ReviewEditedError(
                "You have edited this project's review. Analysing it again starts "
                "a new review; your edited one is kept and can be restored.")
        job = JOBS.create(project_id, "analyse")
    thread = threading.Thread(
        target=_run_analysis, args=(job, project_id, options or {}), daemon=True
    )
    thread.start()
    return job


def _finish(job: Job, project_id: str, status: str, message: str,
            change: Optional[Callable] = None) -> None:
    """Record a job's outcome in the manifest, then give it its final status.

    Jobs live in memory; the manifest is what a restarted app reads. Without
    this a build that failed just before the app was closed left a project
    that simply said "analysed", with no trace that a build was attempted or
    why it did not produce a model.

    The manifest is written *before* the job turns terminal: a client that
    polls the job and reads the project the moment it finishes must find the
    project already saying so.
    """

    def apply(manifest: Dict[str, Any]) -> None:
        if change is not None:
            change(manifest)
        manifest["last_job"] = {
            "job_id": job.id,
            "kind": job.kind,
            "status": status,
            "error": job.error,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        if status == "FAILED" and job.result.get("refusal"):
            manifest["last_job"]["refusal"] = job.result["refusal"]

    try:
        update_manifest(project_id, apply)
    except (OSError, ValueError):
        # The project was deleted or its manifest is unreadable. The job still
        # ends; there is just nowhere durable left to say so.
        pass
    job.finished_at = time.time()
    job.emit(status, message)


def _fail(job: Job, project_id: str, error: BaseException) -> None:
    """End a job on an exception: cancelled, timed out, or failed."""
    if isinstance(error, JobCancelled) or job.cancel_event.is_set():
        job.error = None
        _finish(job, project_id, "CANCELLED",
                "Cancelled. The project is unchanged.")
        return
    if isinstance(error, subprocess.TimeoutExpired):
        job.error = ("Analysis timed out." if job.kind == "analyse"
                     else "Generation timed out.")
    else:
        job.error = str(error) or error.__class__.__name__
    _finish(job, project_id, "FAILED", job.error)


def _promote(source: str, destination: str) -> None:
    """Move one finished file into place, replacing what was there."""
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    try:
        _replace(source, destination)
    except OSError:
        # A different volume, or a reader that would not let go: copy instead.
        shutil.copy2(source, destination)


def _work_dir(project_id: str, job: Job) -> str:
    """A private directory for one job, inside its project."""
    return os.path.join(project_dir(project_id), ".work", job.id)


def _discard(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)
    parent = os.path.dirname(path)
    try:
        if os.path.basename(parent) == ".work" and not os.listdir(parent):
            os.rmdir(parent)
    except OSError:
        pass


def _run_analysis(job: Job, project_id: str, options: Dict[str, Any]) -> None:
    root = project_dir(project_id)
    manifest = load_manifest(project_id)

    # Everything is written into a private directory and moved into the
    # project only when the whole analysis has succeeded. Written in place, a
    # re-analysis that failed or was cancelled halfway left the new drawing's
    # walls beside the old analysis's furniture, and the next build combined
    # them.
    work = _work_dir(project_id, job)
    os.makedirs(work, exist_ok=True)
    geometry_path = os.path.join(work, "geometry.json")
    building_path = os.path.join(work, "building.json")
    graph_path = os.path.join(work, "scene_graph.json")
    review_path = os.path.join(work, "review.json")
    dxf_path = os.path.join(root, manifest["dxf"]["filename"])
    several = options.get("drawings")

    try:
        # --- 1. DXF reconstruction ----------------------------------------
        #
        # In-process and deterministic. It must be the *same* reconstruction
        # the build step uses: running one reader here and another in main.py
        # would let the two disagree about the drawing's unit, and every
        # furniture position the user then reviews would be in a frame the
        # built model does not share.
        job.emit("EXTRACTING_DXF", "Reading %s (CPU, no API key)..." % (
            "%d CAD drawings, one floor or more in each" % len(several) if several
            else "the CAD drawing"))
        from recon import compat as recon_compat
        from recon.ir import ReconstructionError
        from recon.pipeline import reconstruct

        building: Any = dxf_path
        if several:
            from recon import multifile
            reconstruct = multifile.reconstruct
            building = [multifile.Sheet(path=os.path.join(root, d["file"]), name=d["name"],
                                        title=d["title"], source=d["source"]) for d in several]

        try:
            model = reconstruct(
                building,
                wall_height=float(options.get("wall_height") or _configured_wall_height()),
                user_scale=options.get("scale") or None,
                diagnostics_dir=os.path.join(root, "output", "diagnostics"),
                storeys=options.get("storeys") or None,
            )
        except ReconstructionError as exc:
            from recon import explain

            told = explain.refusal(exc.failures or [str(exc)], exc.stage)
            job.result["refusal"] = told
            job.emit("EXTRACTING_DXF", "Refused at stage '%s': %s. Diagnostics are in "
                     "output/diagnostics." % (exc.stage, "; ".join(told["detail"][:3])))
            raise RuntimeError(explain.sentence(told)) from exc

        job.check_cancelled()
        model.to_json(building_path)
        recon_compat.write_geometry_json(model, geometry_path)

        summary = model.summary()
        job.emit("EXTRACTING_DXF",
                 "Reconstructed %d building(s) with %d storey(s): %d walls, "
                 "%d rooms and %d openings (%s)."
                 % (summary["buildings"], summary["levels"], summary["walls"],
                    summary["rooms"], summary["openings"],
                    model.units.unit_name if model.units else "unknown units"))
        for item in model.review[:3]:
            job.emit("EXTRACTING_DXF", "Review: %s" % item.get("message"))
        for warning in model.validation.get("warnings", [])[:3]:
            job.emit("EXTRACTING_DXF", "Note: %s" % warning)

        # --- 2. Vision analysis -------------------------------------------
        #
        # The only step that can leave this machine, and only with all three
        # of: photographs attached, the user not having declined AI for this
        # run, and a Gemini key configured. Anything less furnishes the rooms
        # from the drawing, on the CPU — and says which condition decided it,
        # so "nothing was uploaded" is a statement the user can read, not an
        # inference.
        images_dir = os.path.join(root, "images")
        has_images = bool(manifest.get("images"))
        ai_declined = options.get("use_ai") is False
        ai_key = _ai_key_configured()
        use_ai = has_images and not ai_declined and ai_key
        job.result["analysis"] = {
            "ai_used": use_ai,
            "images_sent": len(manifest.get("images") or []) if use_ai else 0,
            "reason": ("reference images analysed with Gemini" if use_ai
                       else "no reference images" if not has_images
                       else "AI analysis switched off for this run" if ai_declined
                       else "no Gemini API key configured"),
        }

        if not use_ai:
            if not has_images:
                job.emit("ANALYSING", "No reference images: deterministic CPU reconstruction, "
                                      "rooms furnished from their drawn types. No AI or network.")
            elif ai_declined:
                job.emit("ANALYSING", "AI analysis is switched off: the reference images were "
                                      "not sent anywhere. Rooms are furnished from their drawn "
                                      "types. No AI or network.")
            else:
                job.emit("ANALYSING", "No Gemini API key is configured, so the reference images "
                                      "were not sent anywhere. Rooms are furnished from their "
                                      "drawn types instead; add a key in Settings to analyse "
                                      "the photographs.")
            _write_empty_review(graph_path, review_path, geometry_path, options)
        else:
            job.emit("ANALYSING",
                     f"Sending {len(manifest['images'])} reference image(s) to Google "
                     "Gemini for analysis, with the plan's overall dimensions and floor area, "
                     "ceiling height, room count and wall count (the drawing itself is not "
                     "uploaded)...")
            command = child_command(
                os.path.join(MODULES_DIR, "scene_analyzer.py"),
                [
                    geometry_path, graph_path,
                    "--images", images_dir,
                    "--review-out", review_path,
                    "--wall-height", str(options.get("wall_height", 3.0)),
                    # The user agreed: `use_ai` above is false without it.
                    "--use-ai",
                ],
            )
            if options.get("model"):
                command += ["--model", options["model"]]
            if options.get("single_room"):
                command.append("--single-room")

            analysis = _run_child(job, command, cwd=DATA_ROOT,
                                  timeout=limits.VISION_STEP)
            # Exit code 2 means "no usable observations" — a degraded result,
            # not a failure; the shell is still valid and worth reviewing.
            if analysis.returncode not in (0, 2):
                raise RuntimeError(f"Scene analysis failed: {_tail(analysis.stderr)}")
            for line in (analysis.stdout or "").splitlines():
                if line.startswith("[VISION]"):
                    job.emit("ANALYSING", line.replace("[VISION] ", ""))

        job.check_cancelled()
        for name in REVIEW_FILES:
            if not os.path.isfile(os.path.join(work, name)):
                raise RuntimeError("Analysis finished without writing %s." % name)
        with _manifest_lock(project_id):
            current = load_manifest(project_id)
            if _review_edited(project_id, current):
                _keep_previous_review(project_id, current)
        for name in REVIEW_FILES:
            _promote(os.path.join(work, name), os.path.join(root, "data", name))

        def analysed(manifest: Dict[str, Any]) -> None:
            manifest["stage"] = "analysed"
            # What the reviewed scene was measured with. Generation rebuilds
            # the drawing from the DXF, and must do so at the same scale and
            # storey height or the furniture the user placed no longer fits
            # the walls.
            manifest["analysis_options"] = {
                key: options[key] for key in ("wall_height", "scale", "storeys", "drawings")
                if options.get(key) is not None
            }
            manifest["analysed_dxf"] = dict(manifest["dxf"])
            manifest["analysed_drawings"] = manifest.get("drawings")
            manifest.pop("review_edited_at", None)
            # A model built from the previous analysis no longer matches what
            # the review now shows; it stays on disk, but is not "the result".
            manifest.pop("outputs", None)

        _finish(job, project_id, "READY_FOR_REVIEW",
                "Analysis complete. Review the detections.", analysed)
        _prune_drawings(project_id)

    except Exception as exc:  # noqa: BLE001 - surfaced to the client
        _fail(job, project_id, exc)
    finally:
        _discard(work)


def _ai_key_configured() -> bool:
    """Whether a Gemini key is available to the vision stage."""
    try:
        import credentials

        return bool(credentials.status().get("configured"))
    except Exception:  # noqa: BLE001 - no key is the safe answer
        return bool(os.environ.get("GEMINI_API_KEY"))


def _write_empty_review(graph_path, review_path, geometry_path, options) -> None:
    """Produce a reviewable graph for a DXF-only project."""
    sys.path.insert(0, MODULES_DIR)
    from vision import pipeline, review as review_mod

    with open(geometry_path, "r", encoding="utf-8") as fh:
        geometry = json.load(fh)

    config = pipeline.PipelineConfig(wall_height=options.get("wall_height", 3.0))
    result = pipeline.analyse([], geometry, config, log=lambda *a: None)
    result.graph.save(graph_path)
    write_json(review_path, review_mod.build_review(result.graph))


# ---------------------------------------------------------------------------
# Review
# ---------------------------------------------------------------------------


#: What one analysis produces and a review edits. They describe each other —
#: furniture positions are only meaningful with the walls they were placed
#: against — so they are kept, replaced and restored together.
REVIEW_FILES = ("geometry.json", "building.json", "scene_graph.json", "review.json")

#: Where the last edited review goes when an analysis replaces it.
PREVIOUS_REVIEW = "previous-review"


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    """The object in ``path``, or ``None`` if it is missing or unreadable."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _review_edited(project_id: str, manifest: Dict[str, Any]) -> bool:
    """Whether the current scene holds changes the user made by hand."""
    if manifest.get("review_edited_at"):
        return True
    if "review_edited_at" in manifest or manifest.get("stage") not in ("analysed", "generated"):
        return False
    # Edited before the manifest recorded it: the graph remembers its last edit.
    graph = _read_json(os.path.join(project_dir(project_id), "data", "scene_graph.json"))
    edits = ((graph or {}).get("diagnostics") or {}).get("user_edits") or {}
    return bool(edits.get("total_changes"))


def _mark_edited(project_id: str) -> None:
    def change(manifest: Dict[str, Any]) -> None:
        manifest["review_edited_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")

    update_manifest(project_id, change)


def _keep_previous_review(project_id: str, manifest: Dict[str, Any]) -> None:
    """Copy the current review aside, complete, before anything replaces it.

    Built beside its final name and moved into place, so an interrupted copy
    never stands where a good one was.
    """
    data = os.path.join(project_dir(project_id), "data")
    kept = os.path.join(data, PREVIOUS_REVIEW)
    building = kept + ".new"
    shutil.rmtree(building, ignore_errors=True)
    os.makedirs(building)
    for name in REVIEW_FILES:
        # A project from an early version may lack building.json; the rest of
        # its review is still worth keeping.
        if os.path.isfile(os.path.join(data, name)):
            shutil.copy2(os.path.join(data, name), os.path.join(building, name))
    write_json(os.path.join(building, "about.json"), {
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "review_edited_at": manifest.get("review_edited_at"),
        "analysis_options": manifest.get("analysis_options") or {},
        # The drawings it was made from, which may have changed since.
        "dxf": manifest.get("analysed_dxf") or manifest.get("dxf"),
        "drawings": manifest.get("analysed_drawings"),
    })
    if os.path.isdir(kept):
        shutil.rmtree(kept)
    _replace(building, kept)


def restore_previous_review(project_id: str) -> Dict[str, Any]:
    """Bring back the review the last analysis replaced; the two change places."""
    project_id = _safe_project_id(project_id)
    with _manifest_lock(project_id):
        manifest = load_manifest(project_id)
        _refuse_while_busy(project_id, "The review")
        data = os.path.join(project_dir(project_id), "data")
        kept = os.path.join(data, PREVIOUS_REVIEW)
        about = _read_json(os.path.join(kept, "about.json"))
        if about is None or not os.path.isfile(os.path.join(kept, "scene_graph.json")):
            raise FileNotFoundError("this project has no earlier review to restore")

        restoring = os.path.join(data, "restoring-review")
        shutil.rmtree(restoring, ignore_errors=True)
        shutil.copytree(kept, restoring)
        try:
            _keep_previous_review(project_id, manifest)
            for name in REVIEW_FILES:
                if os.path.isfile(os.path.join(restoring, name)):
                    _promote(os.path.join(restoring, name), os.path.join(data, name))
        finally:
            shutil.rmtree(restoring, ignore_errors=True)

        def change(manifest: Dict[str, Any]) -> None:
            manifest["stage"] = "analysed"
            manifest["analysis_options"] = about.get("analysis_options") or {}
            manifest["review_edited_at"] = about.get("review_edited_at")
            manifest.pop("outputs", None)
            if about.get("dxf"):
                # A review is only good with the drawings it was made from.
                back = about.get("drawings") or []
                kept = {about["dxf"]["filename"], *(d["filename"] for d in back)}
                manifest["removed_drawings"] = [
                    d for d in [*(manifest.get("removed_drawings") or []),
                                *(manifest.get("drawings") or [])]
                    if d["filename"] not in kept]
                for key, value in (("dxf", about["dxf"]), ("drawings", back)):
                    manifest[key] = value
                    manifest["analysed_" + key] = value
                if not back:
                    manifest.pop("drawings")

        update_manifest(project_id, change)
        _prune_drawings(project_id)
    return get_review(project_id)


#: The review items that ask how the plans stack, as the user is asked.
_FLOOR_QUESTIONS = {
    "STOREYS_NOT_APPLIED":
        "The floor order set earlier does not fit this drawing, so it was not used. "
        "Set it again if the floors below are wrong.",
    "AMBIGUOUS_LEVEL_STRUCTURE":
        "Some plans on this sheet look like the same floor repeated, and the drawing does "
        "not say how they stack. Put the floors of one building together, in order.",
    "FILE_ORDER_ASSUMED":
        "Not every file says which floor it is, so those were taken in the order the files "
        "are listed.",
    "TYPICAL_STOREYS_INFERRED":
        "A typical floor plan does not say which floors it is, so it was used for the ones "
        "the other plans leave open. Check how many floors were built.",
    "TYPICAL_FLOOR_COUNT_UNKNOWN":
        "A typical floor plan does not say how many floors it is, so it was built once. "
        "Naming them in its title, as in TYPICAL FLOOR PLAN (1ST TO 9TH FLOOR), builds them all.",
    "STOREY_ORDER_ASSUMED":
        "The drawing names these floors but not which plan is which, so they are in the "
        "order it lists them.",
    "LOW_LEVEL_REGISTRATION":
        "Some floors could not be lined up reliably with the floor below. Check that they "
        "belong to the same building.",
}


def _floors(root: str) -> Optional[Dict[str, Any]]:
    """How the sheet's plans stack into buildings, for the user to correct.

    ``None`` for a sheet with one plan, which has nothing to stack, and for a
    model written before plans had ids. A plan that stands for several storeys
    is one plan here, with the storeys it is repeated for in ``copies``: it is
    drawn once, and is moved as one.
    """
    model = _read_json(os.path.join(root, "data", "building.json")) or {}
    plans: List[Dict[str, Any]] = []
    stacks: List[List[str]] = []
    for building in model.get("buildings") or []:
        stack = []
        original: Dict[str, Dict[str, Any]] = {}
        for level in sorted(building.get("levels") or [], key=lambda l: l.get("index", 0)):
            if level.get("repeats") in original:
                plan = original[level["repeats"]]
                plan["copies"].append(
                    {"name": level.get("name", ""), "elevation": level.get("elevation", 0.0)})
                plan["storeys"], plan["top_name"] = 1 + len(plan["copies"]), level.get("name", "")
                continue
            stats = level.get("stats") or {}
            plan_id = stats.get("structure")
            if not plan_id:
                return None
            low, high = level.get("bounds_min") or (0, 0), level.get("bounds_max") or (0, 0)
            stack.append(plan_id)
            plans.append({
                "id": plan_id, "name": level.get("name", ""), "title": level.get("title"),
                "drawing": stats.get("drawing"),
                # The floors that repeat it: how many it stands for, itself
                # included, and the highest of them.
                "copies": [], "storeys": 1, "top_name": level.get("name", ""),
                "designation": level.get("designation", "assumed"),
                "elevation": level.get("elevation", 0.0),
                "elevation_source": level.get("elevation_source", "datum"),
                "rooms": len(level.get("rooms") or []),
                "size": [round(high[0] - low[0], 2), round(high[1] - low[1], 2)],
                "outline": [[[round(x, 2), round(y, 2)] for x, y in ring]
                            for ring in level.get("footprint_parts") or []],
            })
            original[level.get("id")] = plans[-1]
        stacks.append(stack)
    if len(plans) < 2:
        return None
    raised = {r.get("code") for r in model.get("review") or []}
    message = next((text for code, text in _FLOOR_QUESTIONS.items() if code in raised), None)
    return {"settled": message is None, "message": message, "plans": plans,
            "buildings": stacks}


def _levels(root: str) -> List[Dict[str, Any]]:
    """Every storey of every building, lowest first, and the rooms on it.

    What the review lists rooms by. ``repeats`` names the storey a storey is a
    copy of; its rooms are drawn, furnished and edited there.
    """
    model = _read_json(os.path.join(root, "data", "building.json")) or {}
    out = []
    for building in model.get("buildings") or []:
        for level in sorted(building.get("levels") or [], key=lambda l: l.get("index", 0)):
            out.append({
                "id": level.get("id", ""), "name": level.get("name", ""),
                "building_id": building.get("id", ""), "building": building.get("name", ""),
                "index": level.get("index", 0), "elevation": level.get("elevation", 0.0),
                "repeats": level.get("repeats"),
                "drawing": (level.get("stats") or {}).get("drawing"),
                "rooms": [r.get("id") for r in level.get("rooms") or []],
            })
    return out


def get_review(project_id: str) -> Dict[str, Any]:
    """The review payload, with how the floors stack beside it.

    The floors come from ``building.json`` each time and are not part of the
    cached review, which is about the scene graph.
    """
    return _with_floors(_safe_project_id(project_id), _get_review(project_id))


def _with_floors(project_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """A review with its floors beside it, and each repeated plan in it once."""
    import repeats

    root = project_dir(project_id)
    payload = dict(payload)
    payload["floors"] = _floors(root)
    payload["levels"] = _levels(root)
    hidden = repeats.copied_rooms(_read_json(os.path.join(root, "data", "building.json")) or {})
    if hidden:
        payload["rooms"] = [r for r in payload.get("rooms") or [] if r.get("id") not in hidden]
    return payload


def _get_review(project_id: str) -> Dict[str, Any]:
    """Serve the review payload, rebuilding it when it is not the current one.

    ``review.json`` is a cache of ``build_review``; the scene graph is the
    original. It is rebuilt when it predates a field the UI needs, when it
    cannot be read, and when it is older than the graph — which is what a
    crash between saving an edit and refreshing this file leaves behind.
    """
    root = project_dir(_safe_project_id(project_id))
    path = os.path.join(root, "data", "review.json")
    graph_path = os.path.join(root, "data", "scene_graph.json")
    if not os.path.exists(path) and not os.path.exists(graph_path):
        raise FileNotFoundError("run analysis before requesting the review")

    payload = _read_json(path)
    if payload is not None and "vocabulary" in payload:
        try:
            if os.path.getmtime(path) >= os.path.getmtime(graph_path):
                return payload
        except OSError:
            return payload

    if not os.path.exists(graph_path):
        raise FileNotFoundError("re-run analysis; this project's review is out of date")

    sys.path.insert(0, MODULES_DIR)
    from vision import review as review_mod
    from vision.schema import SceneGraph

    payload = review_mod.build_review(SceneGraph.load(graph_path))
    write_json(path, payload)
    return payload


def apply_review_edits(project_id: str, edits: Dict[str, Any]) -> Dict[str, Any]:
    """Apply the user's review decisions and refresh the review payload.

    Refused while a job is running on the project. An analysis would replace
    the edit when it finished, and a build has already taken its copy of the
    scene, so the edit would be missing from the model it seemed to be in.
    """
    project_id = _safe_project_id(project_id)
    with _manifest_lock(project_id):
        _refuse_while_busy(project_id, "The review")
        return _apply_review_edits_locked(project_id, edits)


def _apply_review_edits_locked(project_id: str, edits: Dict[str, Any]) -> Dict[str, Any]:
    sys.path.insert(0, MODULES_DIR)
    from vision import review as review_mod
    from vision.schema import SceneGraph

    root = project_dir(_safe_project_id(project_id))
    graph_path = os.path.join(root, "data", "scene_graph.json")
    review_path = os.path.join(root, "data", "review.json")

    if not os.path.exists(graph_path):
        raise FileNotFoundError("run analysis before applying edits")

    import repeats

    graph = SceneGraph.load(graph_path)
    copied = repeats.copies(_read_json(os.path.join(root, "data", "building.json")) or {})
    if copied and repeats.edits_a_copy(edits, graph, copied):
        raise ValueError("that floor repeats another one; change the floor it repeats and "
                         "every copy follows")
    updated, report = review_mod.apply_edits(graph, edits)
    repeats.mirror(graph, updated, copied)
    updated.save(graph_path)
    payload = review_mod.build_review(updated)
    write_json(review_path, payload)
    if report.to_dict()["total_changes"]:
        _mark_edited(project_id)

    # Every edit is followed by a deterministic re-check so the user sees the
    # consequences of what they just did, not of what the analysis produced.
    # Report-only: nothing here overrules a manual placement.
    return {
        "report": report.to_dict(),
        "review": _with_floors(project_id, payload),
        "validation": recheck_project(project_id),
    }


def recheck_project(
    project_id: str,
    *,
    apply_corrections: bool = False,
    respect_user_edits: bool = True,
) -> Dict[str, Any]:
    """Re-validate the edited scene graph without re-running any model.

    Cheap enough to call after every edit: the checks are geometric predicates
    over the graph, with no network access and no VLM.

    A report can be asked for at any time; ``apply_corrections`` changes the
    scene and so, like any other edit, is refused while a job is running.
    """
    if apply_corrections:
        project_id = _safe_project_id(project_id)
        with _manifest_lock(project_id):
            _refuse_while_busy(project_id, "The review")
            return _recheck(project_id, True, respect_user_edits)
    return _recheck(project_id, False, respect_user_edits)


def _recheck(project_id: str, apply_corrections: bool,
             respect_user_edits: bool) -> Dict[str, Any]:
    sys.path.insert(0, MODULES_DIR)
    from vision import recheck as recheck_mod
    from vision.schema import SceneGraph

    root = project_dir(_safe_project_id(project_id))
    graph_path = os.path.join(root, "data", "scene_graph.json")
    if not os.path.exists(graph_path):
        raise FileNotFoundError("run analysis before validating")

    graph = SceneGraph.load(graph_path)
    before = SceneGraph.load(graph_path) if apply_corrections else None
    report = recheck_mod.recheck(
        graph,
        apply_corrections=apply_corrections,
        respect_user_edits=respect_user_edits,
    )

    if apply_corrections:
        import repeats
        from vision import review as review_mod

        repeats.mirror(before, graph, repeats.copies(
            _read_json(os.path.join(root, "data", "building.json")) or {}))
        graph.save(graph_path)
        write_json(os.path.join(root, "data", "review.json"),
                   review_mod.build_review(graph))
        _mark_edited(project_id)

    return report.to_dict()


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


def start_generation(project_id: str, options: Optional[Dict[str, Any]] = None) -> Job:
    """Build the Blender scene from the reviewed scene graph.

    ``options["lighting"]`` is a preset name or a ``lighting_config`` object.
    It is resolved here, so an unknown preset is a 400 now rather than a
    failed job later, and saved as the project's ``data/lighting.json`` —
    which is what a rebuild uses until the user chooses again. Omitting it
    leaves the project's saved choice in place.
    """
    options = _check_options(options or {})
    manifest = load_manifest(project_id)
    graph_path = os.path.join(project_dir(project_id), "data", "scene_graph.json")
    if not os.path.exists(graph_path):
        raise ValueError("analyse the project before generating")
    if drawings_changed(project_id, manifest):
        raise ValueError("The drawings were changed after this review was made from them. "
                         "Analyse them again before building.")

    resolved = None
    if options.get("lighting") is not None:
        import lighting_config

        try:
            resolved = lighting_config.resolve(options["lighting"])
        except lighting_config.LightingError as exc:
            raise ValueError(str(exc)) from exc

    # Registered before anything is written: a second request for a project
    # that is already building is refused here, and so cannot change the
    # lighting file underneath the build that is reading it.
    with _manifest_lock(project_id):
        job = JOBS.create(project_id, "generate")
    try:
        if resolved is not None:
            lighting_config.write(resolved, os.path.join(
                project_dir(project_id), "data", lighting_config.SETTINGS_FILENAME))

            def chosen(manifest: Dict[str, Any]) -> None:
                manifest["lighting"] = resolved["preset"]

            update_manifest(project_id, chosen)
    except Exception as exc:
        job.error = str(exc)
        job.finished_at = time.time()
        job.emit("FAILED", job.error)
        raise

    thread = threading.Thread(
        target=_run_generation, args=(job, project_id, options or {}), daemon=True
    )
    thread.start()
    return job


#: Files a build produces, in the order they are promoted into the project.
#: ``model.glb`` is last: it is what the viewer loads, so by the time it
#: changes everything that describes it is already in place.
BUILD_OUTPUTS = ("scene.blend", "walkthrough.mp4", "glb_validation.json", "model.glb")

#: What ``manifest["outputs"]`` lists — the deliverables, not the reports.
DELIVERABLES = ("model.glb", "scene.blend", "walkthrough.mp4")


def _blender_available() -> bool:
    from render.renderer import blender_executable

    return bool(blender_executable())


BLENDER_MISSING = (
    "Blender was not found on this computer, and it is what builds the 3D model. "
    "Install Blender 4.2 or newer from https://www.blender.org/download/ and try "
    "again. If it is installed somewhere unusual, set the ARCHX3D_BLENDER "
    "environment variable to the full path of blender.exe."
)


def _run_generation(job: Job, project_id: str, options: Dict[str, Any]) -> None:
    """Build the project in a private working directory, then promote it.

    ``main.py`` reads ``data/`` and writes ``output/`` under its data root.
    The build is pointed at a directory of its own (``<project>/.work/<job>``)
    with the project's reviewed files copied in, and its results are moved
    into the project only once the whole build has succeeded.

    This replaced staging every project through the server's one shared
    ``data/`` and ``output/``. That needed a global lock to be merely correct,
    left whatever the last build wrote lying where the next could pick it up,
    and — because results were copied out file by file — let a failed rebuild
    leave a project holding a new ``scene.blend`` beside an old ``model.glb``.
    Now a build can only ever see its own files, and a project's outputs
    change all together or not at all: a failed, cancelled or timed-out
    rebuild leaves the previous model exactly as it was.
    """
    root = project_dir(project_id)
    work = _work_dir(project_id, job)
    holding_slot = False

    try:
        manifest = load_manifest(project_id)
        job.emit("GENERATING_GEOMETRY", "Preparing the reviewed scene graph...")

        if not _blender_available():
            raise RuntimeError(BLENDER_MISSING)

        # The last deterministic gate before render time. It reports and does
        # not correct: reaching this point means the user looked at the scene
        # and chose it, so the build follows their decision and records what
        # was questionable rather than quietly rearranging their work.
        try:
            validation = recheck_project(project_id)
            job.result["validation"] = validation
            if validation["total_issues"]:
                job.emit(
                    "GENERATING_GEOMETRY",
                    f"Pre-build check: {validation['errors']} error(s), "
                    f"{validation['warnings']} warning(s); building as reviewed",
                )
        except Exception as error:  # never block a build on the checker itself
            job.emit("GENERATING_GEOMETRY", f"Pre-build check skipped: {error}")

        _acquire_build_slot(job)
        holding_slot = True

        work_data = os.path.join(work, "data")
        work_output = os.path.join(work, "output")
        os.makedirs(work_data, exist_ok=True)
        os.makedirs(work_output, exist_ok=True)
        for name in ("geometry.json", "building.json", "scene_graph.json", "lighting.json"):
            source = os.path.join(root, "data", name)
            if os.path.exists(source):
                shutil.copy2(source, os.path.join(work_data, name))

        job.emit("BUILDING_SCENE", "Building geometry, materials and lighting in Blender...")
        analysed_with = manifest.get("analysis_options") or {}
        several = analysed_with.get("drawings")
        command = child_command(
            os.path.join(BASE_DIR, "main.py"),
            [
                *(os.path.join(root, name) for name in (
                    [d["file"] for d in several] if several
                    else [manifest["dxf"]["filename"]])),
                # Build from the graph the user just reviewed. --skip-vision
                # would be wrong here: it treats an existing graph as stale
                # and deletes it, discarding every edit made during review.
                "--use-scene-graph",
            ],
        )
        rendering = not options.get("skip_render", True)
        if not rendering:
            command.append("--skip-render")
        if several:
            # Which floor each file is was settled before the analysis.
            command += ["--floor-titles", json.dumps(
                [{k: d.get(k) for k in ("name", "title", "source")} for d in several])]
        if analysed_with.get("scale"):
            command += ["--scale", repr(float(analysed_with["scale"]))]
        if analysed_with.get("wall_height"):
            command += ["--wall-height", repr(float(analysed_with["wall_height"]))]
        if analysed_with.get("storeys"):
            # The floors the user put in order, or the build would stack them
            # its own way under the furniture placed on theirs.
            command += ["--storeys", json.dumps(analysed_with["storeys"])]

        environment = dict(os.environ)
        # The build's whole world: main.py and the Blender it starts resolve
        # data/ and output/ from here (see modules/app_paths.py).
        environment["ARCHX3D_DATA_ROOT"] = work
        environment.pop("ARCHX3D_BASE_DIR", None)

        # A log from an earlier build must not be read as this one's.
        _remove_quietly(os.path.join(root, "output", "build.log"))
        result = _run_child(job, command, cwd=work, env=environment,
                            timeout=limits.build_limit(video=rendering))
        job.result["build_log"] = _save_build_log(root, result)
        if result.returncode != 0:
            raise RuntimeError("The 3D build failed: %s" % _failure_summary(result.stderr))

        job.check_cancelled()
        job.emit("EXPORTING_GLB", "Exporting the web model...")
        if not os.path.isfile(os.path.join(work_output, "model.glb")):
            raise RuntimeError("Blender finished but produced no model.glb")

        produced = []
        for name in BUILD_OUTPUTS:
            source = os.path.join(work_output, name)
            destination = os.path.join(root, "output", name)
            if os.path.isfile(source):
                _promote(source, destination)
                if name in DELIVERABLES:
                    produced.append(name)
            elif os.path.isfile(destination):
                # This build did not make one (a walkthrough is only rendered
                # on request), and the one already there shows the previous
                # model. Left in place it would be offered as this build's.
                try:
                    os.remove(destination)
                except OSError:
                    pass
        produced.sort(key=DELIVERABLES.index)

        # The model is the deliverable; the video is an extra. One that could
        # not be made is reported, and does not cost the user the model.
        video_problem = None
        if rendering and "walkthrough.mp4" not in produced:
            about = _read_json(os.path.join(work_output, "walkthrough.json")) or {}
            video_problem = ("The walkthrough video was not made: %s. The 3D model is "
                             "complete." % (about.get("reason") or "see the build log"))
            job.result["video_problem"] = video_problem

        def generated(manifest: Dict[str, Any]) -> None:
            manifest.pop("video_problem", None)
            if video_problem:
                manifest["video_problem"] = video_problem
            manifest["stage"] = "generated"
            manifest["outputs"] = produced
            manifest["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")

        _finish(job, project_id, "COMPLETED",
                f"Generation complete ({', '.join(produced)})."
                + (f" {video_problem}" if video_problem else ""), generated)

    except Exception as exc:  # noqa: BLE001 - surfaced to the client
        _fail(job, project_id, exc)
    finally:
        if holding_slot:
            _GENERATION_LOCK.release()
        _discard(work)


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _save_build_log(root: str, result: subprocess.CompletedProcess) -> bool:
    """Keep the build's full log beside its outputs. Whether it was written.

    The job reports a few lines; the reason a build failed is usually thirty
    lines further up. ``output/build.log`` is the one place to look, and is
    what a bug report should attach.
    """
    try:
        os.makedirs(os.path.join(root, "output"), exist_ok=True)
        with open(os.path.join(root, "output", "build.log"), "w", encoding="utf-8") as fh:
            fh.write("exit code: %s\n\n--- log ---\n%s\n--- output ---\n%s\n"
                     % (result.returncode, result.stderr or "", result.stdout or ""))
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _tail(text: Optional[str], lines: int = 8) -> str:
    if not text:
        return "no output"
    return " | ".join(text.strip().splitlines()[-lines:])


_LOG_PREFIX = re.compile(r"^\d{2}:\d{2}:\d{2} \[(?P<level>[A-Z_]+)\]\s*")


def _failure_summary(log: Optional[str], limit: int = 600) -> str:
    """The reason a pipeline run failed, in a form fit to show a person.

    ``main.py`` logs ``HH:MM:SS [ERROR] message`` lines; the last few of those
    are the explanation. The raw tail that used to be shown was mostly command
    lines and separators, with the one useful sentence somewhere inside.
    Timestamps and the ``STDERR:`` relay prefix are dropped, and a traceback
    is reduced to its final line.
    """
    if not log or not log.strip():
        return "the build stopped without saying why; see output/build.log"

    errors: List[str] = []
    for line in log.splitlines():
        match = _LOG_PREFIX.match(line)
        if not match or match.group("level") not in ("ERROR", "CRITICAL"):
            continue
        message = line[match.end():].strip()
        if message.startswith("STDERR:"):
            message = message[len("STDERR:"):].strip()
        elif message.startswith("STDOUT:"):
            continue
        if not message or message.startswith(("File \"", "Traceback", "^")):
            continue
        if set(message) <= set("=-"):
            continue
        errors.append(message)

    if not errors:
        return _tail(log, 3)[:limit]
    # The first error names the stage; the last ones say what went wrong.
    chosen = errors[:1] + [e for e in errors[-4:] if e not in errors[:1]]
    summary = " ".join(chosen)
    return summary if len(summary) <= limit else summary[: limit - 1].rstrip() + "…"
