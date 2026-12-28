"""
ArchX3D — Pipeline Orchestrator
=================================
Runs the full 2D DXF → 3D model pipeline:

  Step 1: DXF Reconstruction (modules/recon) — deterministic, CPU-only
  Step 2: Scene Analysis    (scene_analyzer.py)   — with --images and --use-ai
          or AI Styling     (style_generator.py)  — legacy, with --ai-styling
  Step 3: Blender 3D Gen    (blender_generator.py)
  Step 4: Video Stitching   (video_stitcher.py)
  Step 5: Evaluation        (evaluation/engine.py)     — with --evaluate
  Step 6: Refinement        (optimizer/pipeline.py)    — with --refine

Usage:
  python main.py <input.dxf>                        # unfurnished shell
  python main.py <input.dxf> --furnish              # furnished from the drawing
  python main.py ground.dxf first.dxf second.dxf    # one drawing per floor
  python main.py <input.dxf> --use-ai --images ref1.jpg ref2.jpg

Step 1 needs no API key, no network and no model: it reads the CAD geometry,
resolves the drawing's units from its own evidence, reconstructs wall systems,
rooms and openings, and refuses to continue if the result does not validate.
Everything after it is optional enrichment. "No API key" never means
"no building".

Nothing is sent to Google Gemini unless it is asked for in that run: --use-ai
sends the photographs named with --images, and --ai-styling sends the plan's
coordinates. A key in the environment is not consent. --offline refuses both.

Supplying reference photographs with --use-ai runs the vision pipeline, which
produces data/scene_graph.json — furniture, lighting, finishes and
spatial relationships — and the Blender step rebuilds the room from it.
Without images the pipeline still produces the architectural shell.
"""

import subprocess
import sys
import os
import json
import argparse
import logging
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

sys.path.insert(0, os.path.join(BASE_DIR, 'modules'))
from child_process import child_command, quiet_spawn_kwargs  # noqa: E402
import limits  # noqa: E402
from app_paths import code_path, data_path, ensure_data_dirs  # noqa: E402

# Code and data are the same directory in a source checkout and different ones
# inside a frozen bundle; see modules/app_paths.py.
MODULES_DIR = code_path('modules')
CONFIG_PATH = code_path('config.json')
DATA_DIR = data_path('data')
OUTPUT_DIR = data_path('output')

# --- Configuration ---
#: An explicit Blender to use, or "" to search for one. Kept as a module-level
#: name because scripts set it; the search itself lives in
#: `render.renderer.blender_executable` so the build step, the preview
#: renderer and the optimiser all agree on which Blender runs. Prefer
#: `--blender` or the ARCHX3D_BLENDER environment variable to editing this.
BLENDER_EXECUTABLE_PATH = ""
# ---------------------


def resolve_blender(explicit: str = ""):
    """The Blender to build with, or ``None`` with the places searched logged.

    A path the user named (``--blender``, ``ARCHX3D_BLENDER``) that does not
    exist is reported as such rather than silently replaced by another
    Blender: someone who pointed at a specific install should learn that it
    was not there, not discover later that a different version built their
    model.
    """
    from render.renderer import blender_candidates, blender_executable

    requested = explicit or BLENDER_EXECUTABLE_PATH or os.environ.get("ARCHX3D_BLENDER", "")
    if requested and not os.path.isfile(requested):
        log.error(f"Blender not found at the requested path: {requested}")
        return None

    found = blender_executable(requested)
    if found:
        return found

    log.error("Blender was not found. Searched:")
    seen = set()
    for candidate in blender_candidates() or []:
        if candidate not in seen:
            seen.add(candidate)
            log.error(f"  - {candidate}")
    log.error("  - 'blender' on PATH, and the standard install folders")
    log.error("Install Blender 4.2 or newer from https://www.blender.org/download/, "
              "or pass --blender <path to blender.exe>, or set ARCHX3D_BLENDER.")
    return None

# Set up logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%H:%M:%S'
)
log = logging.getLogger("ArchX3D")

# The log carries non-ASCII text (dashes, room names in any script). When the
# output is a pipe — the API server reads it as UTF-8 — Python on Windows would
# otherwise encode it in the ANSI codepage and the reader would see mojibake.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # pragma: no cover - replaced streams
        pass


def to_dxf(path, number=0):
    """The drawing as a DXF: a DWG is converted by an external converter first.

    Everything after this runs on the DXF exactly as for a DXF input. Decided
    by content, so a DWG saved with a .dxf name is converted too. See
    modules/cad/dwg.py. ``number`` keeps two files of one name apart.
    """
    from cad import dwg as cad_dwg

    if not cad_dwg.is_dwg(path):
        return path
    converter = cad_dwg.find_converter()
    log.info(f"Input is an {cad_dwg.release_name(cad_dwg.dwg_version(path))}; "
             + (f"converting to DXF with {converter.describe()}" if converter
                else "no DWG converter is installed"))
    stem = os.path.splitext(os.path.basename(path))[0]
    converted = os.path.join(
        DATA_DIR, (f"{number}_" if number else "") + stem + ".converted.dxf")
    try:
        converted = cad_dwg.convert_to_dxf(path, converted, converter=converter)
    except cad_dwg.DwgConversionError as exc:
        log.error(f"DWG conversion failed: {exc}")
        sys.exit(1)
    log.info(f"Converted DWG -> {converted}")
    return converted


def floor_drawings(paths, names, *, in_order=False, titles=None, scale=None):
    """The drawings of a building issued one file per floor, bottom floor first.

    ``titles`` is what the wizard settled, one entry per file, and is taken as
    it is. Otherwise each file is read once on its own to see what it holds.
    Stops, naming the file, when a floor is in doubt: a building with a floor
    missing or in the wrong place is worse than none.
    """
    from recon import multifile

    if titles is not None:
        if len(titles) != len(paths):
            log.error("--floor-titles must have one entry per drawing")
            sys.exit(1)
        return [multifile.Sheet(path=p, name=t.get("name") or n, title=t.get("title"),
                                source=t.get("source"))
                for p, n, t in zip(paths, names, titles)]

    entries = []
    for path, name in zip(paths, names):
        log.info(f"  Reading {name}")
        entries.append(multifile.Entry(path=path, name=name, found=multifile.inspect(
            path, name=name, user_scale=scale)))
    if in_order:
        multifile.in_order(entries)
    settled = multifile.settle(entries)
    for entry in settled:
        if entry.status == "used":
            floors = [floor["name"] for floor in entry.as_dict()["floors"]]
            log.info("  %s: %s (from %s; %s, %.2f x %.2f m, %d rooms)" % (
                entry.name, ", ".join(floors) or "floor not stated",
                {"title": "its title", "layer": "its layers", "file name": "its file name",
                 "order": "the order given", "you": "the order given"}.get(entry.source, "-"),
                entry.found.unit, *entry.found.size, entry.found.rooms))
        elif entry.status == "left out":
            log.warning("  %s: left out. %s" % (entry.name, entry.reason))
        for note in entry.notes:
            log.warning("  %s: %s" % (entry.name, note))
    problems = multifile.problems(settled)
    if problems:
        log.error("These drawings cannot be put together as one building:")
        for problem in problems:
            log.error("  - %s", problem)
        log.error("Leave a drawing out, give its file a name that says the floor "
                  "(first_floor.dxf), or list the files bottom floor first and add "
                  "--floors-in-order.")
        sys.exit(1)
    return multifile.sheets(settled)


def load_config():
    """Load pipeline config or use defaults."""
    defaults = {
        "layer_names": ["WALLS"],
        "scale_factor": 1.0,
        "arc_segments": 16,
        "auto_detect_layer": True,
        "deduplicate": True,
        "skip_styling": False,
        "wall_height": 3.0,
        "vision": {
            "enabled": True,
            "model": "gemini-flash-latest",
            "fallback_model": "gemini-flash-lite-latest",
            "cache": True,
            "cache_dir": ".cache/vision",
            "max_images": 6,
            "images_dir": "reference_images",
            "include_uncertain": False,
        },
    }
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, 'r') as f:
                user = json.load(f)
            return {**defaults, **user}
        except Exception as e:
            log.warning(f"Failed to load config: {e}. Using defaults.")
    return defaults


IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".bmp")


def resolve_reference_images(cli_images, vision_cfg):
    """Expand --images entries (files or directories) into a list of images.

    Falls back to the configured ``images_dir`` when nothing was passed, so a
    project can simply keep its references in ``reference_images/``.
    """
    entries = cli_images
    if not entries:
        default_dir = os.path.join(BASE_DIR, vision_cfg.get("images_dir", "reference_images"))
        if os.path.isdir(default_dir):
            entries = [default_dir]
        else:
            return []

    resolved = []
    for entry in entries:
        path = entry if os.path.isabs(entry) else os.path.join(BASE_DIR, entry)
        if os.path.isfile(path):
            resolved.append(os.path.abspath(path))
        elif os.path.isdir(path):
            resolved.extend(
                os.path.abspath(os.path.join(path, name))
                for name in sorted(os.listdir(path))
                if name.lower().endswith(IMAGE_EXTENSIONS)
            )
        else:
            log.warning(f"Reference image path not found: {entry}")

    max_images = vision_cfg.get("max_images", 6)
    if len(resolved) > max_images:
        log.info(f"Using the first {max_images} of {len(resolved)} reference images")
        resolved = resolved[:max_images]

    return resolved


def _log_scene_graph_summary(path):
    """Print a short account of what the vision step reconstructed."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            graph = json.load(f)
    except Exception as e:
        log.warning(f"Could not read scene graph summary: {e}")
        return

    objects = graph.get("objects", [])
    built = [o for o in objects if not o.get("uncertain")]
    confidence = graph.get("diagnostics", {}).get("confidence", {})

    log.info(f"  Scene: {graph.get('room', {}).get('room_type', '?')} "
             f"({graph.get('room', {}).get('style', '?')})")
    log.info(f"  Objects: {len(built)} buildable / {len(objects)} detected"
             + (f", mean confidence {confidence.get('mean')}" if confidence.get("mean") else ""))
    log.info(f"  Lights: {len(graph.get('lights', []))}, "
             f"openings: {len(graph.get('openings', []))}")

    validation = graph.get("diagnostics", {}).get("validation", {})
    if validation.get("total_issues"):
        log.info(f"  Validation: {validation.get('corrected', 0)} auto-corrected, "
                 f"{validation.get('uncorrected', 0)} unresolved")


def withhold_ai_key():
    """Take the key out of the environment that every later step inherits."""
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        os.environ.pop(name, None)


def engine_statement(*, offline: bool, vision: bool, styling: bool):
    """What this build runs on, stated before it starts.

    The geometry is always the deterministic CPU engine. AI is optional
    enrichment on top of it, and whether it — and so the network — is used is
    said outright, so a build is never silently AI-assisted.
    """
    ai = []
    if vision:
        ai.append("vision scene analysis")
    if styling:
        ai.append("text styling")
    lines = ["Engine:   deterministic CPU reconstruction"]
    if offline or not ai:
        lines.append("AI:       disabled")
        lines.append("Network:  not required")
    else:
        lines.append("AI:       enabled (%s)" % ", ".join(ai))
        lines.append("Network:  required for %s only; geometry does not use it" % ", ".join(ai))
    if offline:
        lines.append("Mode:     OFFLINE")
    return lines


#: Hard limit on a pipeline step that names no limit of its own, seconds.
STEP_TIMEOUT = limits.DEFAULT_STEP


def validate_glb(glb_path, building_path):
    """Check the exported GLB against the model it was built from.

    Returns ``(usable, report)``. ``usable`` is False only when the file is
    not a readable GLB at all — that is a failed build. A GLB that parses but
    disagrees with the building (a storey missing, the wrong extent) is
    reported loudly and left in place, with the report beside it, because the
    measurement is a diagnostic and the user may still want to open the file.
    """
    import glb_validate

    try:
        with open(building_path, "r", encoding="utf-8") as fh:
            building = json.load(fh)
    except (OSError, ValueError):
        building = None
    report = glb_validate.validate(glb_path, building)
    try:
        with open(os.path.join(os.path.dirname(glb_path), "glb_validation.json"),
                  "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
    except OSError:
        pass
    unreadable = any(str(e).startswith(("unreadable GLB", "malformed geometry"))
                     for e in report.get("errors", []))
    return (not unreadable), report


def run_step(command, description, critical=True, timeout=None):
    """Execute a pipeline step as a subprocess, stopped after ``timeout`` seconds."""
    timeout = timeout or STEP_TIMEOUT
    log.info(f"{'='*50}")
    log.info(f"STEP: {description}")
    log.info(f"CMD:  {' '.join(command) if isinstance(command, list) else command}")
    log.info(f"{'='*50}")

    try:
        result = subprocess.run(
            command,
            check=True,
            text=True,
            capture_output=True,
            # Decode child output as UTF-8 regardless of the console codepage;
            # without this a non-ASCII log line from a step raises on Windows.
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            # No console window per step in the desktop app; see child_process.
            **quiet_spawn_kwargs(),
        )
        if result.stdout.strip():
            for line in result.stdout.strip().split('\n'):
                log.info(f"  {line}")
        log.info(f"[OK] {description} - SUCCESS")
        return True

    except subprocess.CalledProcessError as e:
        log.error(f"[FAIL] {description} - FAILED (exit code {e.returncode})")
        if e.stderr:
            for line in e.stderr.strip().split('\n')[-10:]:  # Last 10 lines
                log.error(f"  STDERR: {line}")
        if e.stdout:
            for line in e.stdout.strip().split('\n')[-5:]:
                log.error(f"  STDOUT: {line}")
        if critical:
            sys.exit(1)
        return False

    except subprocess.TimeoutExpired:
        log.error(f"[TIMEOUT] {description} - TIMED OUT (>{timeout}s)")
        if critical:
            sys.exit(1)
        return False

    except OSError as e:
        log.error(f"[OS_ERROR] {description} - OS ERROR: {e}")
        if critical:
            sys.exit(1)
        return False


def render_walkthrough(blender, frames_dir):
    """Render and join the walkthrough video. Returns why it failed, or None.

    A second Blender opens the scene the model step saved. Rendering used to
    happen in the model step itself, after the export: a video that ran past
    the limit failed that step, and the finished model was discarded with it.

    Never fatal, and never partial — frames from a render that was stopped
    halfway would join into a film that ends in the middle of the building.
    """
    scene = os.path.join(OUTPUT_DIR, "scene.blend")
    if not os.path.isfile(scene):
        return "the Blender scene it is rendered from was not saved"
    video = os.path.join(OUTPUT_DIR, "walkthrough.mp4")
    started = time.monotonic()
    os.environ["ARCHX3D_RENDER_FRAMES"] = "1"
    try:
        rendered = run_step(
            [blender, "--background", scene, "--python-exit-code", "1",
             "--python", os.path.join(MODULES_DIR, "blender_generator.py")],
            "Step 4: Walkthrough Rendering", critical=False, timeout=limits.VIDEO_STEP)
    finally:
        os.environ.pop("ARCHX3D_RENDER_FRAMES", None)
    if not rendered:
        import shutil
        shutil.rmtree(frames_dir, ignore_errors=True)
        if time.monotonic() - started >= limits.VIDEO_STEP:
            return ("rendering it took longer than the %d minutes allowed"
                    % (limits.VIDEO_STEP // 60))
        return "Blender could not render its frames"
    if not (os.path.isdir(frames_dir) and os.listdir(frames_dir)):
        return "Blender rendered no frames"
    stitched = run_step(
        child_command(os.path.join(MODULES_DIR, "video_stitcher.py")),
        "Step 4: Video Stitching", critical=False, timeout=limits.STITCH_STEP)
    if not stitched or not os.path.isfile(video):
        return "its frames could not be joined into a video"
    return None


def main():
    parser = argparse.ArgumentParser(
        description="ArchX3D: Convert 2D DXF floor plans to 3D Blender models"
    )
    parser.add_argument(
        "input_dxf",
        nargs='*',
        default=[os.path.join(BASE_DIR, "test_floorplan.dxf")],
        metavar="drawing",
        help="The floor plan as a DXF, or a DWG when a DWG converter is installed "
             "(default: test_floorplan.dxf). Several files are the floors of one "
             "building: each is placed by the storey its own title names, else its "
             "file name (GF.dxf, 02_first_floor.dxf), else the order given, bottom "
             "floor first"
    )
    parser.add_argument(
        "--floors-in-order",
        action="store_true",
        help="With several drawings: they are listed bottom floor first, whatever "
             "their titles and file names say"
    )
    parser.add_argument(
        "--floor-titles",
        type=json.loads,
        default=None,
        metavar="JSON",
        # How the server passes on what was settled in the wizard.
        help=argparse.SUPPRESS
    )
    parser.add_argument(
        "--images",
        nargs="+",
        default=None,
        help="Reference interior photographs (files or a directory). They are "
             "analysed only with --use-ai, and otherwise stay on this computer"
    )
    parser.add_argument(
        "--use-ai",
        action="store_true",
        help="Agree to send the photographs named with --images to Google "
             "Gemini, which reads furniture, materials and lighting from them. "
             "Needs GEMINI_API_KEY. Without this option nothing is sent"
    )
    parser.add_argument(
        "--ai-styling",
        action="store_true",
        help="Agree to send the plan's wall, room and opening coordinates to "
             "Google Gemini for wall colours and floor materials (legacy; used "
             "only when no photographs are analysed)"
    )
    parser.add_argument(
        "--skip-vision",
        action="store_true",
        help="Do not analyse photographs, even with --use-ai"
    )
    parser.add_argument(
        "--use-scene-graph",
        action="store_true",
        help="Build from the existing data/scene_graph.json without re-analysing "
             "(used after the wizard's review step)"
    )
    parser.add_argument(
        "--vision-model",
        default=None,
        help="Override the vision model (default: config.json vision.model)"
    )
    parser.add_argument(
        "--no-vision-cache",
        action="store_true",
        help="Bypass the cached vision responses and re-query the model"
    )
    parser.add_argument(
        "--include-uncertain",
        action="store_true",
        help="Build low-confidence detections instead of withholding them"
    )
    parser.add_argument(
        "--skip-styling",
        action="store_true",
        help="Do not run the legacy text styling, even with --ai-styling"
    )
    parser.add_argument(
        "--skip-render",
        action="store_true",
        help="Skip frame rendering and video stitching (export GLB/blend only)"
    )
    parser.add_argument(
        "--evaluate",
        action="store_true",
        help="Score the reconstruction against the reference photographs and "
             "write output/evaluation/ (needs numpy and Pillow)"
    )
    parser.add_argument(
        "--refine",
        action="store_true",
        help="Plan improvements from the evaluation and run the optimisation "
             "loop, keeping only changes that measurably help. Implies "
             "--evaluate; each iteration is a Blender rebuild, so budget "
             "minutes"
    )
    parser.add_argument(
        "--refine-iterations",
        type=int,
        default=8,
        help="Optimisation budget in iterations (default: 8)"
    )
    parser.add_argument(
        "--layers",
        type=str,
        default=None,
        help="DEPRECATED and ignored. The reconstruction classifies every "
             "layer itself, from its name and its geometry. Accepted so "
             "existing scripts keep running; it warns and changes nothing"
    )
    parser.add_argument(
        "--scale",
        type=float,
        default=None,
        help="Metres per DXF unit. Overrides the reconstruction's own unit "
             "resolution — use only when the drawing's evidence is wrong"
    )
    parser.add_argument(
        "--furnish",
        action="store_true",
        help="Furnish every room from its drawn type (bedroom, kitchen, ...) "
             "with the deterministic furnishing programme the wizard uses. "
             "No AI, no network; works with --offline. Ignored when reference "
             "images are analysed or --use-scene-graph is given"
    )
    parser.add_argument(
        "--wall-height",
        type=float,
        default=None,
        help="Storey height in metres (1.5-20). Overrides config.json "
             "'wall_height' for this build"
    )
    parser.add_argument(
        "--storeys",
        type=json.loads,
        default=None,
        metavar="JSON",
        help="Which plans on the sheet are floors of which building, bottom "
             "floor first, when the drawing does not say: "
             '[["s3","s1","s2"],["s4"]]. '
             "Plan ids are in building.json, "
             "under level_structure"
    )
    parser.add_argument(
        "--diagnostics",
        default=None,
        help="Directory for the reconstruction diagnostics bundle "
             "(default: output/diagnostics). Pass '' to disable"
    )
    parser.add_argument(
        "--lighting",
        default=None,
        help="Lighting for the build: a preset (auto, daylight, overcast, "
             "golden_hour, evening, night, studio) or a path to a JSON file in "
             "the shape documented in modules/lighting_config.py. Default: "
             "config.json 'lighting', else auto"
    )
    parser.add_argument(
        "--blender",
        default="",
        help="Path to blender.exe. Default: ARCHX3D_BLENDER, then the standard "
             "install locations, newest version first"
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Guarantee that nothing is sent to any AI service: refuses "
             "--use-ai and --ai-styling, and withholds the API key from every "
             "step. Setting ARCHX3D_OFFLINE=1 does the same for every run"
    )

    # Drawings may stand before, after or between the options.
    args = parser.parse_intermixed_args()
    config = load_config()

    if os.environ.get("ARCHX3D_OFFLINE", "") not in ("", "0"):
        args.offline = True
    if args.offline:
        # A contradiction is refused rather than resolved: either reading of
        # it would surprise somebody, and one of them uploads.
        if args.use_ai or args.ai_styling:
            parser.error("--offline (or ARCHX3D_OFFLINE) cannot be combined with "
                         "--use-ai or --ai-styling")
        # The steps that talk to Gemini check this themselves as well.
        withhold_ai_key()
        os.environ["ARCHX3D_OFFLINE"] = "1"

    if args.wall_height is not None:
        if not (1.5 <= args.wall_height <= 20.0):
            log.error(f"--wall-height must be between 1.5 and 20 metres, not {args.wall_height}")
            sys.exit(1)
        config["wall_height"] = args.wall_height
        # Blender reads config.json itself and cannot see this process's
        # arguments, so the override travels in the environment it inherits.
        os.environ["ARCHX3D_WALL_HEIGHT"] = repr(float(args.wall_height))
    else:
        # Never inherit another run's override.
        os.environ.pop("ARCHX3D_WALL_HEIGHT", None)

    drawings = [os.path.abspath(p) for p in args.input_dxf]
    missing = [p for p in drawings if not os.path.exists(p)]
    if missing:
        for path in missing:
            log.error(f"Input DXF file not found: {path}")
        sys.exit(1)

    # Ensure the writable directories exist (see modules/app_paths.py)
    ensure_data_dirs()

    sources = [os.path.basename(p) for p in drawings]
    drawings = [to_dxf(p, n if len(drawings) > 1 else 0) for n, p in enumerate(drawings, 1)]
    input_dxf = drawings[0]

    geometry_json = os.path.join(DATA_DIR, "geometry.json")
    building_json = os.path.join(DATA_DIR, "building.json")
    # None means "the default place"; an empty string means "nowhere".
    if args.diagnostics is None:
        diagnostics_dir = os.path.join(OUTPUT_DIR, "diagnostics")
    else:
        diagnostics_dir = args.diagnostics or None
    styling_json = os.path.join(DATA_DIR, "styling.json")
    scene_graph_json = os.path.join(DATA_DIR, "scene_graph.json")

    vision_cfg = config.get("vision", {})
    # May fall back to the configured folder. That is for --evaluate, which
    # compares on this computer; only photographs named in this run are sent.
    reference_images = resolve_reference_images(args.images, vision_cfg)
    run_vision = (args.use_ai and bool(args.images) and bool(reference_images)
                  and not args.skip_vision and not args.use_scene_graph
                  and vision_cfg.get("enabled", True))
    # Decided up front (not inside Step 2) so the stale-scene-graph cleanup
    # below sees the same "will vision actually run" answer that Step 2 acts
    # on. Otherwise a missing key left run_vision True, the cleanup branch
    # never fired, and a leftover scene_graph.json from an earlier run with a
    # key silently furnished this "unfurnished" build.
    vision_key_missing = run_vision and not os.environ.get("GEMINI_API_KEY")
    if vision_key_missing:
        run_vision = False

    # --layers is no longer how walls are found: the reconstruction classifies
    # every layer itself, by AIA/ISO convention and by vernacular, and an
    # explicit list is now a restriction rather than a requirement. It is kept
    # because scripts pass it, and reported so nobody assumes it still steers
    # the extraction.
    if args.layers:
        log.warning("--layers is ignored by the reconstruction engine, which "
                    "classifies layers from their names and the geometry. "
                    "Restricting to %r is no longer necessary.", args.layers)

    skip_styling = args.skip_styling or config.get("skip_styling", False)
    # Asked for by name or not at all: this used to run whenever vision did not,
    # so --skip-vision sent the drawing instead of the photographs.
    run_styling = (args.ai_styling and not run_vision and not args.use_scene_graph
                   and not args.furnish and not skip_styling
                   and bool(os.environ.get("GEMINI_API_KEY")))

    log.info("=" * 60)
    log.info("  ArchX3D Pipeline")
    log.info("=" * 60)
    log.info(f"  Input:    {input_dxf if len(drawings) == 1 else ', '.join(sources)}")
    for line in engine_statement(offline=args.offline, vision=run_vision, styling=run_styling):
        log.info(f"  {line}")
    if args.scale:
        log.info(f"  Scale:    {args.scale} m/unit (overridden)")
    else:
        log.info("  Scale:    resolved from the drawing's own evidence")
    if run_vision:
        log.info(f"  Sending {len(reference_images)} photograph(s) to Google Gemini, with the "
                 "plan's overall dimensions and floor area, ceiling height, room count and "
                 "wall count.")
    elif run_styling:
        log.info("  Sending wall, room and opening coordinates to Google Gemini, "
                 "without names, text or file paths.")
    if run_vision:
        log.info(f"  Vision:   {len(reference_images)} reference image(s), "
                 f"model {args.vision_model or vision_cfg.get('model')}")
    elif vision_key_missing:
        log.info("  Vision:   SKIP (GEMINI_API_KEY not set)")
    elif args.use_scene_graph:
        log.info("  Vision:   SKIP (using the existing scene graph)")
    elif args.skip_vision or args.offline:
        log.info("  Vision:   SKIP (%s)" % ("--offline" if args.offline else "--skip-vision"))
    elif not args.images or not reference_images:
        log.info("  Vision:   SKIP (no reference images named with --images)")
    elif not args.use_ai:
        log.warning("  Vision:   SKIP (the photographs were not sent anywhere; add --use-ai "
                    "to send them to Google Gemini)")
    else:
        log.info("  Vision:   SKIP (disabled in config.json)")
    if args.ai_styling and not run_styling:
        log.warning("  Styling:  SKIP (%s)" % (
            "--skip-styling or config.json" if skip_styling
            else "the scene is furnished another way"
            if run_vision or args.furnish or args.use_scene_graph
            else "GEMINI_API_KEY not set"))
    log.info(f"  Render:   {'SKIP' if args.skip_render else 'Enabled'}")
    log.info(f"  Evaluate: {'Enabled' if (args.evaluate or args.refine) else 'SKIP'}")
    log.info(f"  Refine:   {f'{args.refine_iterations} iterations' if args.refine else 'SKIP'}")
    log.info("=" * 60)

    # =========================================================================
    # STEP 1: DXF Reconstruction (deterministic, CPU-only)
    # =========================================================================
    #
    # Runs in-process rather than as a child: it is pure Python, it is the
    # step whose failure must stop the build, and its diagnostics are worth
    # more than a subprocess exit code.
    log.info("")
    log.info("-" * 60)
    log.info("Step 1: DXF Reconstruction (CPU / offline)")
    log.info("-" * 60)
    from recon import compat as recon_compat          # noqa: E402
    from recon.ir import AMBIGUOUS, ReconstructionError  # noqa: E402
    from recon.pipeline import describe, reconstruct  # noqa: E402

    building = input_dxf
    if len(drawings) > 1 or args.floor_titles is not None:
        from recon.multifile import reconstruct  # noqa: E402,F811
        building = floor_drawings(drawings, sources, in_order=args.floors_in_order,
                                  titles=args.floor_titles, scale=args.scale)
    try:
        model = reconstruct(
            building,
            wall_height=config.get("wall_height", 2.7),
            user_scale=args.scale,
            diagnostics_dir=diagnostics_dir,
            storeys=args.storeys,
        )
    except ReconstructionError as exc:
        log.error("Reconstruction failed at stage '%s': %s", exc.stage, exc)
        for failure in exc.failures:
            log.error("  - %s", failure)
        log.error("No 3D model was generated. Generating one from a "
                  "reconstruction this broken would produce the distorted "
                  "geometry this check exists to prevent.")
        if diagnostics_dir:
            log.error("  Diagnostics written to %s", diagnostics_dir)
        sys.exit(1)

    model.to_json(building_json)
    recon_compat.write_geometry_json(model, geometry_json)

    if model.units and model.units.conflict:
        log.warning("  %s", model.units.conflict)
    for line in describe(model):
        log.info("  %s", line)
    summary = model.summary()
    log.info("  Totals:    %d walls, %d rooms (%.1f m2 floor), %d doors, %d windows",
             summary["walls"], summary["rooms"], summary["floor_area_m2"],
             summary["doors"], summary["windows"])
    for warning in model.validation.get("warnings", [])[:6]:
        log.warning("  ! %s", warning)
    if model.validation.get("status") == AMBIGUOUS:
        log.warning("  REVIEW REQUIRED: %s. The model is built exactly as drawn; "
                    "see review in %s.", model.level_structure.get("reason"),
                    os.path.basename(building_json))
    named = [r.label for r in model.rooms if r.label]
    if named:
        log.info("  Named:     %s", ", ".join(named[:12]) +
                 (" ..." if len(named) > 12 else ""))
    log.info("  Wrote      %s", os.path.basename(building_json))

    # =========================================================================
    # STEP 2: Scene Analysis (vision) — or legacy text styling
    # =========================================================================
    #
    # A stale scene_graph.json from an earlier run would silently furnish this
    # model with the wrong room, so it is cleared unless this run rebuilds it.
    # --use-scene-graph is the deliberate exception: the wizard has already
    # produced and had the user review a graph, and re-running vision would
    # discard their edits.
    if args.use_scene_graph:
        if not os.path.exists(scene_graph_json):
            log.error(f"--use-scene-graph given but {scene_graph_json} does not exist")
            sys.exit(1)
        log.info("Step 2: Using the existing reviewed scene graph")
        _log_scene_graph_summary(scene_graph_json)
        run_vision = False
    elif not run_vision and os.path.exists(scene_graph_json):
        os.remove(scene_graph_json)
        log.info("Removed a stale scene_graph.json from a previous run")

    if args.use_scene_graph:
        pass  # Step 2 already satisfied above.
    elif run_vision:
        cmd_vision = child_command(
            os.path.join(MODULES_DIR, "scene_analyzer.py"),
            [
                geometry_json,
                scene_graph_json,
                "--use-ai",
                "--images", *reference_images,
                "--wall-height", str(config.get("wall_height", 3.0)),
                "--model", args.vision_model or vision_cfg.get("model", "gemini-flash-latest"),
                "--fallback-model", vision_cfg.get("fallback_model", "gemini-flash-lite-latest"),
                "--cache-dir", vision_cfg.get("cache_dir", ".cache/vision"),
                "--max-images", str(vision_cfg.get("max_images", 6)),
            ],
        )
        if args.no_vision_cache or not vision_cfg.get("cache", True):
            cmd_vision.append("--no-cache")
        if args.include_uncertain or vision_cfg.get("include_uncertain", False):
            cmd_vision.append("--include-uncertain")

        # Non-critical: a vision failure still yields a correct shell.
        run_step(cmd_vision, "Step 2: Scene Analysis (vision)", critical=False,
                 timeout=limits.VISION_STEP)

        if os.path.exists(scene_graph_json):
            _log_scene_graph_summary(scene_graph_json)
    elif vision_key_missing:
        log.warning("GEMINI_API_KEY not set — skipping scene analysis.")
        log.warning("The model will be generated unfurnished.")
    elif args.furnish:
        pass  # Handled below, for every path that produced no scene graph.
    else:
        if not run_styling:
            log.info("Step 2: SKIPPED — no AI step was asked for")
        else:
            log.info("Step 2: Legacy text styling (--ai-styling)")
            cmd_style = child_command(
                os.path.join(MODULES_DIR, "style_generator.py"),
                [geometry_json, styling_json, "--use-ai"],
            )
            run_step(cmd_style, "Step 2: AI Style Generation (legacy)", critical=False)

    withhold_ai_key()  # No step after this one talks to an AI service.

    # --furnish: the wizard's DXF-only furnishing, for the CLI. Deterministic
    # and in-process — rooms are furnished from their drawn types, with no
    # model and no network — so it is compatible with --offline. It only fills
    # the gap: a graph from vision, or the wizard's reviewed one, is kept.
    if args.furnish and not args.use_scene_graph and not os.path.exists(scene_graph_json):
        try:
            from vision import pipeline as vision_pipeline  # noqa: E402
            with open(geometry_json, "r", encoding="utf-8") as fh:
                geometry = json.load(fh)
            furnished = vision_pipeline.analyse(
                [], geometry,
                vision_pipeline.PipelineConfig(wall_height=config.get("wall_height", 3.0)),
                log=lambda *a: None)
            furnished.graph.save(scene_graph_json)
            log.info("Step 2: Furnished from the drawing's room types (no AI)")
            _log_scene_graph_summary(scene_graph_json)
        except Exception as exc:  # noqa: BLE001 - enrichment never stops a build
            log.warning(f"--furnish could not furnish the model ({exc}); "
                        "building the unfurnished shell")
            if os.path.exists(scene_graph_json):
                os.remove(scene_graph_json)

    # =========================================================================
    # STEP 3: Blender 3D Generation & Export
    # =========================================================================
    # Lighting, resolved once here and handed to Blender as data/lighting.json
    # (see modules/lighting_config.py). A stale file from an earlier run would
    # silently relight this one, so it is removed unless this run supplies a
    # setting — or is the wizard's --use-scene-graph build, which staged the
    # project's own choice beside the reviewed graph.
    import lighting_config  # noqa: E402
    lighting_json = os.path.join(DATA_DIR, lighting_config.SETTINGS_FILENAME)
    if args.lighting:
        try:
            spec = args.lighting
            if spec.lower().endswith(".json") or os.path.isfile(spec):
                with open(spec, "r", encoding="utf-8") as fh:
                    spec = json.load(fh)
            lighting = lighting_config.resolve(spec)
        except (OSError, ValueError) as exc:
            log.error(f"--lighting {args.lighting!r} cannot be used: {exc}")
            sys.exit(1)
        lighting_config.write(lighting, lighting_json)
        log.info(f"  Lighting: {lighting['preset']} (from --lighting)")
    elif args.use_scene_graph and os.path.exists(lighting_json):
        log.info("  Lighting: the project's own setting (data/lighting.json)")
    else:
        if os.path.exists(lighting_json):
            os.remove(lighting_json)
        configured = config.get("lighting") or "auto"
        log.info("  Lighting: %s (config.json)" % (
            configured if isinstance(configured, str) else configured.get("preset", "auto")))

    blender = resolve_blender(args.blender)
    if not blender:
        log.error("No 3D model was generated. The reconstruction above is saved in %s.",
                  os.path.basename(building_json))
        sys.exit(1)
    log.info(f"  Blender:  {blender}")

    cmd_blender = [
        blender,
        "--background",
        # Without this Blender exits 0 even when the script raised, and a
        # build that crashed halfway was reported as a success. It must come
        # before --python: Blender applies arguments in order.
        "--python-exit-code", "1",
        "--python",
        os.path.join(MODULES_DIR, "blender_generator.py")
    ]
    # Everything this step is about to write is removed first. A leftover
    # model.glb from an earlier run is otherwise indistinguishable from this
    # run's result — the one-shot API would serve the previous drawing's model
    # — and leftover frames would be stitched into this run's video.
    output_glb = os.path.join(OUTPUT_DIR, "model.glb")
    for name in ("model.glb", "scene.blend", "glb_validation.json", "walkthrough.mp4",
                 "walkthrough.json"):
        stale = os.path.join(OUTPUT_DIR, name)
        if os.path.isfile(stale):
            os.remove(stale)
    frames_dir = os.path.join(OUTPUT_DIR, 'frames')
    if os.path.isdir(frames_dir):
        import shutil
        shutil.rmtree(frames_dir, ignore_errors=True)

    run_step(cmd_blender, "Step 3: Blender 3D Generation & Export",
             timeout=limits.MODEL_STEP)

    if config.get("export", {}).get("glb", True):
        if not os.path.isfile(output_glb):
            log.error("[FAIL] Blender finished but wrote no model.glb. "
                      "No 3D model was generated.")
            sys.exit(1)
        usable, glb_report = validate_glb(output_glb, building_json)
        for problem in glb_report.get("errors", []):
            log.error("  GLB check: %s", problem)
        for note in glb_report.get("warnings", [])[:6]:
            log.warning("  GLB check: %s", note)
        if not usable:
            log.error("[FAIL] The exported model.glb is not a readable GLB.")
            sys.exit(1)
        if glb_report.get("ok"):
            checks = glb_report.get("checks", {})
            log.info("  GLB check: OK (%s mesh nodes, %s storey(s) verified against %s)",
                     checks.get("mesh_nodes", "?"), checks.get("model_storeys", "?"),
                     os.path.basename(building_json))
        else:
            log.error("  The GLB does not match the reconstructed building; see "
                      "output/glb_validation.json. The file is kept for inspection.")

    # =========================================================================
    # STEP 4: Walkthrough video (optional)
    # =========================================================================
    if not args.skip_render:
        problem = render_walkthrough(blender, frames_dir)
        if problem:
            log.warning("No walkthrough video: %s. The 3D model is complete.", problem)
        with open(os.path.join(OUTPUT_DIR, "walkthrough.json"), "w", encoding="utf-8") as fh:
            json.dump({"made": problem is None, "reason": problem}, fh, indent=2)
    else:
        log.info("Step 4: Walkthrough video — SKIPPED (--skip-render)")

    # =========================================================================
    # STEP 5: Reconstruction Evaluation (optional)
    # =========================================================================
    #
    # Reads what Step 3's preview pass already wrote and measures it against
    # the reference photographs. Non-critical and never destructive: it only
    # measures, and a build is still a build if nobody scored it.
    if args.evaluate or args.refine:
        cmd_evaluate = child_command(
            os.path.join(MODULES_DIR, "evaluation", "engine.py")
        )
        if reference_images:
            cmd_evaluate += ["--images", os.path.dirname(reference_images[0])]
        run_step(cmd_evaluate, "Step 5: Reconstruction Evaluation", critical=False)

    # =========================================================================
    # STEP 6: Planning & Optimisation (optional)
    # =========================================================================
    #
    # Plans changes from the evaluation's findings and executes them, keeping
    # only what measurably improves the score. Non-critical: a build that was
    # not improved is still the build.
    if args.refine:
        cmd_refine = child_command(
            os.path.join(MODULES_DIR, "optimizer", "pipeline.py"),
            ["--max-iterations", str(args.refine_iterations)],
        )
        run_step(cmd_refine, "Step 6: Planning & Optimisation", critical=False)

    # =========================================================================
    # Summary
    # =========================================================================
    log.info("")
    log.info("=" * 60)
    log.info("  ArchX3D Pipeline - COMPLETE")
    log.info("=" * 60)

    outputs = {
        "geometry.json": os.path.join(DATA_DIR, "geometry.json"),
        "scene_graph.json": scene_graph_json,
        "model.glb": os.path.join(OUTPUT_DIR, "model.glb"),
        "scene.blend": os.path.join(OUTPUT_DIR, "scene.blend"),
        "walkthrough.mp4": os.path.join(OUTPUT_DIR, "walkthrough.mp4"),
        "preview/manifest.json": os.path.join(OUTPUT_DIR, "preview", "manifest.json"),
    }
    if args.evaluate or args.refine:
        outputs["evaluation/report.html"] = os.path.join(
            OUTPUT_DIR, "evaluation", "report.html")
    if args.refine:
        for name in ("planner_report.json", "optimization_history.json",
                     "metrics.json"):
            outputs[f"refinement/{name}"] = os.path.join(
                OUTPUT_DIR, "refinement", name)
    for name, path in outputs.items():
        if os.path.exists(path):
            size = os.path.getsize(path)
            log.info(f"  [OK] {name:20s} ({size:>10,} bytes)")
        else:
            log.info(f"  [--] {name:20s} (not generated)")


if __name__ == "__main__":
    main()
