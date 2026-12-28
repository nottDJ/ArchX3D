# ArchX3D

**ArchX3D** converts 2D architectural DXF floor plans into 3D GLB models and
walkthrough videos. The geometry engine is deterministic and runs entirely on
the CPU: **no API key is needed to reconstruct a building**. AI is an optional
enrichment layer that adds furniture, finishes and lighting from reference
photographs — it never decides where a wall is.

**Using it rather than building it?** Start with the
[User guide](docs/USER_GUIDE.md): installing, the workflow, the viewer, where
your files are, and troubleshooting. Release state and evidence:
[`RELEASE_STATUS.md`](RELEASE_STATUS.md).

## Features
- **Deterministic CAD reconstruction** (`modules/recon/`): resolves the
  drawing's units from its own evidence, classifies every entity as building
  or documentation, reconstructs wall systems with measured thicknesses,
  separates the sheet into structures, derives rooms from wall topology, and
  finds doors and windows as real openings. Offline, reproducible, and
  validated before anything is built.
- **Buildings and storeys from the drawing's own words**: two plans on one
  sheet become two buildings or two storeys of one building only on the
  evidence of plan titles, layer level tokens and block designations — and are
  flagged as ambiguous, not guessed at, when the drawing does not settle it.
- **Validation before 3D**: a reconstruction that does not describe a building
  is refused with diagnostics rather than exported as a distorted model, and
  the exported GLB is checked back against the model it came from
  (`modules/glb_validate.py`).
- **Measured against ground truth**: a 79-drawing corpus with exact truth
  (`tests/corpus/`) holds the engine to a floor per dataset group on openings,
  walls, rooms, footprint and scale. Current numbers:
  [`docs/CORPUS_REPORT.md`](docs/CORPUS_REPORT.md).
- **Diagnostics bundle**: per-stage SVG and JSON for every run, so a bad
  result can be traced to the stage that produced it.
- **Automated Blender 3D generation**: a direct extrusion of the validated 2D
  model — walls at their own thicknesses, floors on the real footprint,
  openings cut as holes — plus lighting, materials and GLB export.
- **Optional vision enrichment**: with reference photographs, Gemini produces a
  scene graph of furniture, finishes and luminaires.
- **FastAPI bridge server** and an installable **Windows desktop app**.

## Pipeline Architecture

```mermaid
flowchart TD
    DXF[2D DXF floor plan] --> RC[Deterministic Reconstruction<br/>modules/recon/]
    RC --> BJ[(building.json)]
    BJ --> GEO[(geometry.json — projected<br/>for vision and the viewer)]
    GEO --> SA[Scene Analysis<br/>modules/scene_analyzer.py]
    IMG[Reference images] -.-> SA
    SA --> SG[(scene_graph.json)]
    BJ --> BL[Blender 3D Generation<br/>modules/blender_generator.py<br/>modules/blender_build.py]
    SG -.-> BL
    BL --> GLB[model.glb + scene.blend]
    GLB --> VAL[GLB validation<br/>modules/glb_validate.py]
    BL --> PRV[Preview renders<br/>modules/render/]
    PRV --> VID[Video Stitching<br/>modules/video_stitcher.py]
    VID --> MP4[walkthrough.mp4]
    PRV --> EV[Evaluation<br/>modules/evaluation/]
    IMG -.-> EV
    EV --> FIND[Findings + scores]
    FIND --> OPT[Planning &amp; Optimisation<br/>modules/planner · modules/optimizer]
    OPT -->|keep only measured improvements| BL

    classDef opt stroke-dasharray: 4 3
    class SA,EV,OPT opt
```

<sub>Dashed borders mark the optional stages: vision enrichment (`--use-ai`,
never on by itself), evaluation (`--evaluate`) and
refinement (`--refine`). Reconstruction is not among them — it is the only stage
whose failure stops the build.</sub>

The system is orchestrated by `main.py`, which sequences the following stages:

1. **Step 1: DXF Reconstruction** (`modules/recon/`) — deterministic, CPU-only,
   and the only step whose failure stops the build:

       DXF -> read + classify -> units -> opening evidence -> walls
           -> structures -> openings -> rooms -> buildings and storeys
           -> evidence bridge -> validate -> building.json

2. **Step 2: Scene Analysis** (`modules/scene_analyzer.py`) [Optional, needs `--use-ai` and a key]
3. **Step 3: Blender 3D Generation** (`modules/blender_generator.py` +
   `modules/blender_build.py`) — also renders evaluation previews (`modules/render/`)
4. **Step 4: Video Stitching** (`modules/video_stitcher.py`)
5. **Step 5: Reconstruction Evaluation** (`modules/evaluation/`) [Optional, `--evaluate`]
6. **Step 6: Planning & Optimisation** (`modules/planner/`, `modules/optimizer/`) [Optional, `--refine`]

Step 1 is documented in [`docs/RECONSTRUCTION.md`](docs/RECONSTRUCTION.md),
and measured in [`docs/CORPUS_REPORT.md`](docs/CORPUS_REPORT.md).

## Prerequisites
- Python 3.9+
- **Blender 4.2 or newer** (5.0 is what the project is developed against).
  Found automatically: `--blender <path>` if given, else the `ARCHX3D_BLENDER`
  environment variable, else `blender` on `PATH` and the standard install
  folders (`C:\Program Files\Blender Foundation\Blender *`, newest version
  first). A requested path that does not exist is an error, not silently
  replaced by another install.
- **GEMINI_API_KEY** environment variable — **optional**. Needed only for
  vision-based furnishing and styling, and never used unless a run asks for it
  (`--use-ai`, `--ai-styling`). Without it the pipeline still produces a
  complete, geometrically correct building.

## Installation

1. Install required Python packages:
   ```bash
   pip install -r requirements.txt
   ```

## Desktop application (Windows)

An installable app that bundles the frontend and the whole Python pipeline —
**no Python, Node or terminal required** to run it. Blender is detected rather
than bundled, and must be installed separately.

```powershell
.\desktop\build.ps1
# -> desktop/src-tauri/target/release/bundle/nsis/ArchX3D_<version>_x64-setup.exe
```

Projects are written to `%LOCALAPPDATA%\ArchX3D\` and survive uninstalling.
See [`docs/DESKTOP.md`](docs/DESKTOP.md) for the architecture, build
prerequisites and troubleshooting, and [`docs/RELEASING.md`](docs/RELEASING.md)
for how a release is built and what is verified before it ships.

## Usage

### 1. Running the CLI Pipeline
Run the full pipeline directly on a DXF file from the terminal:
```bash
python main.py path/to/your_file.dxf
```

A building issued as one drawing per floor is given as several files:
```bash
python main.py ground.dxf first.dxf second.dxf
```
Each is read in its own unit and placed by the storey its title names, else its
file name (`GF.dxf`, `02_first_floor.dxf`), else the order given, bottom floor
first. Elevations and duplicate files are left out with a message; a set with a
floor in doubt is refused, naming the file. See `modules/recon/multifile.py`.

**Options:**
- `--floors-in-order`: The files are listed bottom floor first, whatever their
  titles and names say.
- `--use-ai`: Agree to send the photographs named with `--images` to Google
  Gemini, which reads furniture, materials and lighting from them. The plan's
  overall dimensions and floor area, ceiling height, room count and wall count
  go with them; the drawing does not. **Without this option nothing is sent, even with a key set.**
- `--images PATH...`: Interior photographs, or a folder of them. Without
  `--use-ai` they stay on this computer.
- `--ai-styling`: Agree to send the plan's wall, room and opening coordinates to
  Gemini for wall colours and floor materials (legacy). No names, text or file
  paths are included.
- `--offline`: Guarantee that nothing is sent to an AI service. Refuses the two
  options above and withholds the key from every step. Setting
  `ARCHX3D_OFFLINE=1` does the same for every run.
- `--furnish`: Furnish every room from its drawn type (bedroom, kitchen, …)
  with the same deterministic programme the wizard uses. No AI and no network,
  so it combines with `--offline`. Without it a CLI build with no reference
  photos is the unfurnished architectural shell.
- `--wall-height`: Storey height in metres (1.5–20), overriding `config.json`
  `wall_height` for this build.
- `--skip-vision`, `--skip-styling`: Switch those steps off even where
  `--use-ai` or `--ai-styling` is given. Neither ever switches the other on.
- `--skip-render`: Skip rendering animation frames and stitching a video, exporting only the GLB model and Blend file.
- `--scale`: Metres per DXF unit, overriding the engine's own unit resolution.
  Use only when the drawing's evidence is genuinely wrong.
- `--diagnostics DIR`: Where to write the per-stage diagnostics bundle
  (default `output/diagnostics`; pass `''` to disable).
- `--lighting PRESET|file.json`: Lighting for the build — `auto` (default: the
  lighting observed in reference photos, else daylight), `daylight`, `overcast`,
  `golden_hour`, `evening`, `night`, `studio`, or a JSON file in the shape
  documented in `modules/lighting_config.py`. The same presets drive the web
  viewer's Lighting panel.
- `--blender PATH`: The Blender to build with. Default: `ARCHX3D_BLENDER`, else
  the newest standard install.
- `--evaluate`: Score the reconstruction against the reference photographs and write `output/evaluation/`.
- `--refine`: Plan improvements from the evaluation and run the optimisation loop (implies `--evaluate`; budget minutes).

**DWG input.** `python main.py plan.dwg` works when a DWG converter is
installed — the free [ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter)
(preferred) or LibreDWG's `dwg2dxf` — or when `ARCHX3D_DWG_CONVERTER` names
one. The DWG is converted to DXF locally and the normal pipeline runs on the
result. There is no reliable Python DWG reader, so without a converter a DWG is
refused with instructions (or save it as DXF from your CAD program). DXF input
never needs a converter. See `modules/cad/dwg.py`.

The reconstruction can also be run on its own, with no Blender and no config:

```bash
python -m modules.recon.pipeline plan.dxf building.json --diagnostics diag/
```

### 2. Running the API Server
Start the FastAPI bridge server to connect with your web frontend:
```bash
python -m uvicorn server:app --host 127.0.0.1 --port 8000
```
The API has no authentication and starts Blender builds, so it is built to
be used from this machine only: it answers to loopback host names, and refuses
requests that change anything when they come from a web page that is not the
app's own (see `server.local_requests_only`). To serve it deliberately under
another name or to another origin, set `ARCHX3D_ALLOWED_HOSTS` and
`ARCHX3D_ALLOWED_ORIGINS` (comma-separated).
**Endpoints:**

*One-shot pipeline*
- `POST /api/generate` — Accepts a `.dxf` file, processes it, and returns paths to the generated assets. Builds the unfurnished shell plus the walkthrough video; reference photographs go through the wizard.
- `GET /output/{filename}` — Serves static output files like `model.glb` or `walkthrough.mp4`.
- `GET /api/capabilities` — Which inputs this machine accepts (`.dwg` only with a converter) and whether Blender was found.

*Wizard (upload → analyse → review and edit → generate)*
- `POST /api/projects` — Create a project from a DXF (`file`), or from several, one per floor (`files`). With several, `drawings` in the answer says which floor each file is, how that is known and what is in doubt.
- `POST /api/projects/{id}/drawings` — Add drawings (`files`) to a project.
- `PUT  /api/projects/{id}/drawings` — Which drawings to keep and which floors each is for: `{"drawings": [{"filename": "a.dxf", "floors": [0], "include": null}]}`. `0` is the ground floor, `-1` the basement, `99` the roof; `null` leaves it to the drawing.
- `GET  /api/projects` — Every project on disk, with any job it is running.
- `GET  /api/projects/{id}` — One project: manifest, folder, generated files, running job.
- `PATCH /api/projects/{id}` — Rename (`{"name": "..."}`); stored with the project.
- `DELETE /api/projects/{id}` — Delete the project's folder. `409` while it has a job running.
- `POST /api/projects/{id}/images` — Attach reference images.
- `POST /api/projects/{id}/analyse` — Reconstruct the drawing and furnish it. Photographs are sent to Gemini only if images are attached, a key is configured, and the body does not say `{"use_ai": false}`. Refused (409, `review_edited`) when it would replace an edited review, unless the body has `"replace_edits": true`; the replaced review is kept and can be restored.
- `GET  /api/projects/{id}/review` — Everything the review step renders.
- `POST /api/projects/{id}/edits` — Apply the user's corrections. Refused (409) while a job is running.
- `POST /api/projects/{id}/review/restore` — Bring back the edited review that the last analysis replaced.
- `POST /api/projects/{id}/validate` — Deterministic re-check of the edited graph (no AI).
- `POST /api/projects/{id}/generate` — Build the Blender scene from the reviewed graph. Body: `{"lighting": "<preset>"}` (optional), `{"skip_render": false}` to also render the walkthrough video. Builds in a private directory and replaces the project's outputs only on success. `409` if the project is already running a job.
- `GET  /api/projects/{id}/model.glb` — Download the result.
- `GET  /api/projects/{id}/files/{name}` — `scene.blend`, `walkthrough.mp4`, `build.log`.
- `GET  /api/jobs/{job_id}` — Poll a background job (analysis or generation).
- `POST /api/jobs/{job_id}/cancel` — Stop a job and everything it started; the project is left as it was.
- `GET  /api/jobs/{job_id}/stream` — The same job as Server-Sent Events: replays its log, then follows it to completion. Drives the `/generate?job_id=` dashboard.
- `GET  /api/jobs/{job_id}/model.glb` — The model that job produced.

### 3. Running the web app
```bash
cd web && npm install && npm run dev
```
In the 3D viewer, the sun button (or **L**) opens the Lighting panel: presets
(As built, Daylight, Overcast, Golden hour, Evening, Night, Studio), sun
direction/height/strength/colour, sky fill, environment, the model's own lamps
(on/off, brightness, recolour), a headlight, exposure and tone mapping.

### 4. Evaluation previews
Deterministic low-resolution renders — one per stored viewpoint — used to score
the reconstruction against the reference photographs. They are produced
automatically after generation, and can be re-run incrementally against an
existing `output/scene.blend`:
```bash
python modules/render/preview.py                  # whole building
python modules/render/preview.py --room room_1    # one room
python modules/render/preview.py --force          # ignore the cache
```
Only the previews affected by a change are re-rendered; a fully cached pass
costs milliseconds. Each viewpoint also emits albedo, depth, normal and ID
passes for the evaluation engine. See
[`docs/RENDER_PIPELINE.md`](docs/RENDER_PIPELINE.md).

### 5. Evaluating the reconstruction
Scores the build against the reference photographs and says **which subsystem
to change** — not just how similar it is:
```bash
python main.py plan.dxf --use-ai --images reference_images/ --evaluate
python modules/evaluation/engine.py            # re-run on an existing build
```
Five axes (colour, material, lighting, layout, objects) produce findings like
*"walnut floor appears too desaturated → MaterialSpecies"* and
*"coffee table sits 38 cm from where the reference places it →
SceneGraphTransform"*. Writes `output/evaluation/` — four JSON documents plus
an HTML report with reference, render and difference overlay side by side. The
engine never modifies the scene graph. See
[`docs/EVALUATION.md`](docs/EVALUATION.md).

### 6. Refining the reconstruction
Plans changes from the evaluation's findings and executes them, keeping only
what measurably improves the score:
```bash
python modules/optimizer/pipeline.py --dry-run     # see the plan, change nothing
python modules/optimizer/pipeline.py               # run it
python main.py plan.dxf --use-ai --images reference_images/ --refine
```
Three lighting complaints about one room become **one** `LightingAdjustment`
rather than three edits. Each action is applied, re-rendered, re-evaluated, and
rolled back unless the score actually rose. DXF geometry, doors, windows and
locked objects are never touched, and no model of any kind is called. Writes
`output/refinement/` — the plan, every attempt including the rejected ones, and
the metrics. See [`docs/REFINEMENT.md`](docs/REFINEMENT.md).

## Documentation

### Platform specifications
The definitive technical specification for where ArchX3D is going. Written for
contributors; normative where they disagree with the current code.

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — The target architecture: layering, package hierarchy, dependency rules, the 22 ports, lifecycle, threading, storage, caching, distributed execution, rendering backends, AI providers, frontend, testing, versioning, and the decision log.
- [`docs/SCENE_GRAPH_SPEC.md`](docs/SCENE_GRAPH_SPEC.md) — Scene Graph v2: entity–component model, identity, the Level abstraction, the operation algebra, journal, snapshots, collaboration, spatial indexing, queries, streaming, IFC alignment, and migration.
- [`docs/PLUGIN_SPEC.md`](docs/PLUGIN_SPEC.md) — The plugin contract: extension points, manifest, lifecycle, discovery, versioning, dependency resolution, capabilities, sandboxing, security, and marketplace readiness.
- [`docs/API_SPEC.md`](docs/API_SPEC.md) — REST, GraphQL, WebSocket, SDK and CLI: resource model, auth, operation-based mutation, errors, rate limits, versioning and deprecation.
- [`docs/PERFORMANCE_GUIDE.md`](docs/PERFORMANCE_GUIDE.md) — Where the time goes, the ranked bottleneck list with expected speedups, budgets, and what must never be optimised.
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — v2 through v5, plus the research programme, datasets, evaluation protocol, publications, and the open-source and commercial strategy.
- [`docs/ENGINEERING_PRINCIPLES.md`](docs/ENGINEERING_PRINCIPLES.md) — The twelve rules that do not change when the roadmap does.
- [`docs/DESIGN_GUIDELINES.md`](docs/DESIGN_GUIDELINES.md) — House style, module shape, naming, types, tests, review checklist, and the anti-patterns this system invites.

### Subsystems
How the code works today.

- [`docs/RECONSTRUCTION.md`](docs/RECONSTRUCTION.md) — The deterministic DXF engine: the intermediate representation, unit resolution, entity classification, wall reconstruction, structures, openings, topology, buildings and storeys, validation and diagnostics — and why each stage is shaped the way it is.
- [`docs/CORPUS_REPORT.md`](docs/CORPUS_REPORT.md) — What the engine measures on 79 drawings with exact ground truth, per group and per drawing. Generated by `tools/corpus/evaluate.py`; [`tests/corpus/README.md`](tests/corpus/README.md) says where each drawing came from, what is real in it, and why each release threshold is what it is.
- [`docs/VIEWER.md`](docs/VIEWER.md) — The interactive architectural viewer: camera modes, roof detection, BVH collision, view modes, room navigation, GLB metadata and performance.
- [`docs/DESKTOP.md`](docs/DESKTOP.md) — The installable Windows app: how the frontend, the frozen Python backend and the Tauri shell fit together, how to build it, and where user data lives.

### Frontend and design
- [`docs/UI_GUIDELINES.md`](docs/UI_GUIDELINES.md) — The UX audit that motivated the redesign, ranked by severity, plus the rules for hierarchy, layout, colour, copy, states and motion.
- [`docs/DESIGN_SYSTEM.md`](docs/DESIGN_SYSTEM.md) — Every token: OKLCH colour ramps, typography, spacing, radius, elevation, motion, and how light and dark are derived.
- [`docs/COMPONENT_LIBRARY.md`](docs/COMPONENT_LIBRARY.md) — All 25 components, their variants, and when *not* to use them.
- [`docs/ACCESSIBILITY.md`](docs/ACCESSIBILITY.md) — WCAG 2.2 AA conformance, measured contrast in both themes, how to test, and the known gaps.
- [`docs/FRONTEND_ARCHITECTURE.md`](docs/FRONTEND_ARCHITECTURE.md) — Structure, state, data flow, bundle budgets, and an honest code-quality review.
- [`docs/VISION_PIPELINE.md`](docs/VISION_PIPELINE.md) — How reference images become a scene graph.
- [`docs/MULTI_IMAGE.md`](docs/MULTI_IMAGE.md) — Room segmentation, image routing, and multi-image fusion.
- [`docs/REGISTRATION.md`](docs/REGISTRATION.md) — Fitting reference sheets to the drawing from their room labels: robust transform fitting, composite-sheet detection, and why the CAD outranks the imagery.
- [`docs/EDITOR.md`](docs/EDITOR.md) — The object editor, the edit API, and incremental validation.
- [`docs/FIDELITY.md`](docs/FIDELITY.md) — Style, materials, palette, lighting, and reference-vs-generated similarity scoring.
- [`docs/APPEARANCE.md`](docs/APPEARANCE.md) — How Blender consumes that appearance data: procedural materials, palette bounds, lighting rig, viewpoint cameras.
- [`docs/RENDER_PIPELINE.md`](docs/RENDER_PIPELINE.md) — Deterministic preview renders: scene hashing, caching, incremental and parallel scheduling, auxiliary render passes, the manifest the evaluation engine consumes.
- [`docs/EVALUATION.md`](docs/EVALUATION.md) — The reconstruction evaluation engine: five axes, findings that name the subsystem to change, scoring that excludes what it could not measure.
- [`docs/REFINEMENT.md`](docs/REFINEMENT.md) — Planning and optimisation: findings into ranked actions, a dependency graph, and a loop that keeps only what it can measure an improvement from.

## Testing
```bash
python -m pytest tests/ -q     # pipeline, engine, API, furnishing (about 2 minutes)
cd web && npm test             # editor, viewer, walk mode, lighting, jobs
cd web && npm run typecheck
ARCHX3D_RENDER_INTEGRATION=1 python -m pytest tests/test_render_blender.py   # needs Blender
```

The reconstruction engine is also *measured*, not only asserted on. The corpus
gates run with the rest of the suite and fail the build with the number that
moved; remeasure and rewrite the report with:

```bash
python -m pytest tests/test_corpus_metrics.py -q
python tools/corpus/evaluate.py
```

## Outputs
All generated content is saved to the following directories:
- `data/` — Intermediate JSON. `building.json` is the validated 2D building
  model and the authority for the 3D build; `geometry.json` is projected from
  it for the vision, furnishing and viewer stages; `styling.json` is legacy.
- `output/diagnostics/` — Per-stage evidence for the run: `entities.json`,
  `units.json`, `walls.json`, `rooms.json`, `doors.json`, `windows.json`,
  `levels.json`, `validation.json`, and the SVG series `debug_raw`,
  `debug_normalized`, `debug_walls`, `debug_rooms`, `debug_openings`,
  `debug_topology`, `debug_structures`, `reconstruction`. Written on failure as
  well as on success.
- `output/` — Contains the final deliverables: `model.glb`, `scene.blend`, and `walkthrough.mp4`
  (H.264 at `render.fps` when ffmpeg is installed, otherwise OpenCV's MPEG-4,
  which desktop players open but browsers do not). The walkthrough orbits the
  building with its ceilings left out so the rooms are visible
  (`render.hide_ceiling` in `config.json`). `glb_validation.json` is the check
  of the exported GLB against `building.json`; a build whose Blender step
  crashed or wrote no readable GLB exits non-zero.
- `output/preview/` — Evaluation renders (`<room>/viewpoint_NN.png`, auxiliary passes, `manifest.json`). Diagnostics, not deliverables.
- `output/evaluation/` — Scores, findings and the HTML report (`evaluation.json`, `per_viewpoint.json`, `per_room.json`, `building_summary.json`, `report.html`).
- `output/refinement/` — The action plan and what came of it (`planner_report.json`, `optimization_history.json`, `metrics.json`).
