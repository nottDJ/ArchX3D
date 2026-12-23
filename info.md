# ArchX3D — Project handover (info.md)

> **Purpose of this file.** A complete, self-contained briefing for the next
> developer or AI agent who continues ArchX3D. It says what the project is, how
> every part works, how to run and test it, what has been done (including in the
> most recent work session), what is broken or unfinished, and what to do next.
> It is kept up to date after every change. The **Work log** at the bottom is
> the chronological record; the rest of the file describes the current state.
>
> Last updated: 2026-11-13 (session 2 — audit, bug fixes and completion work; see "Session 2" in the work log).

---

## 0. TL;DR for the next agent

- **What it is:** a local, offline-capable tool that turns a 2D architectural
  **DXF floor plan** into a **3D model** (`model.glb` + `scene.blend`) and an
  optional **walkthrough video**, with an interactive **web / desktop 3D viewer**.
- **Stack:** Python 3.10 pipeline (ezdxf, shapely, numpy, scipy, OpenCV,
  FastAPI) → **Blender 5.0** (run headless as a subprocess) → Next.js 15 +
  React 19 + react-three-fiber / three.js r185 frontend → optional **Tauri 2**
  Windows desktop shell with a PyInstaller-frozen backend.
- **Geometry is deterministic and needs no API key.** AI (Google Gemini) is an
  optional enrichment layer that reads reference photos and furnishes/styles
  rooms. It never decides where walls are.
- **Health at the end of session 1 (verified 2026-09-30):**
  `python -m pytest tests/ -q` → **1691 passed, 14 skipped** (session start: 1636);
  `cd web && npm run typecheck` → clean; `cd web && npm test` → **187 pass** (start: 164);
  `cd web && npm run build` → clean; `cargo check` (desktop) → OK.
- **Run it:** `python main.py plan.dxf --offline [--lighting night]` (CLI; `.dwg` works
  when a DWG converter is installed) or `python -m uvicorn server:app --port 8000` +
  `cd web && npm run dev` (web app; press **L** in the viewer for lighting).
- **New this session:** Blender auto-discovery (`--blender`), optional DWG input via
  ODA/LibreDWG, one shared lighting model for Blender + viewer (presets, CLI `--lighting`,
  wizard option, viewer Lighting panel), room metadata for CLI builds, paper-space plans,
  API hardening, a viewer roof bug fix. See the Work log.
- **Health at the end of session 2 (verified 2026-11-13, Blender 5.3):**
  `python -m pytest tests/ -q` → **1712 passed, 14 skipped**; with
  `ARCHX3D_RENDER_INTEGRATION=1` the 9 real-Blender tests pass too;
  web typecheck clean, `npm test` 187/187, `npm run build` clean; `cargo check` OK.
  Session 2 fixed eight pipeline/API bugs and finished W1 — see the work log.
- **Read next:** section 3 (architecture), section 9 (known issues), section 10
  (what to do next), and the **Work log** (section 12).

---

## 1. Repository layout

```
ArchX3D/
├── main.py                 CLI orchestrator: DXF → recon → (vision) → Blender → video → (eval/refine)
├── server.py               FastAPI server: wizard API, one-shot /api/generate, static /output and /projects
├── config.json             Pipeline configuration (wall height, render, preview, vision, evaluation, refinement)
├── requirements.txt        Python dependencies
├── info.md                 THIS FILE — the handover document
├── README.md, PRD.md       User-facing readme and the original product requirements
├── modules/                All Python pipeline code (added to sys.path by main.py/server.py)
│   ├── recon/              Deterministic DXF → building reconstruction engine (the core)
│   ├── cad/                Low-level CAD reading helpers (reader, layers, blocks, text, units, openings)
│   ├── blender/            Code that runs *inside Blender*: materials, lighting, camera, palette, styles, metadata
│   ├── blender_generator.py  Blender entry script (run by `blender --background --python`)
│   ├── blender_build.py    Builds walls/floors/ceilings/openings from building.json inside Blender
│   ├── blender_furniture.py  Furniture primitives inside Blender
│   ├── furnish/            Deterministic furnishing programme for DXF-only builds (no AI)
│   ├── vision/             Optional Gemini vision pipeline: images → scene_graph.json
│   ├── semantic/           Semantic classification of rooms/objects
│   ├── registration/       Fits reference sheets/images to the CAD plan
│   ├── render/             Deterministic preview renders (+ aux passes) with caching
│   ├── evaluation/         Scores renders vs reference photos on 5 axes
│   ├── planner/, optimizer/  Turn findings into actions; keep only measured improvements
│   ├── project_api.py      Wizard backend (projects, jobs, analyse, review, edits, generate)
│   ├── app_paths.py        Code root vs writable data root (ARCHX3D_DATA_ROOT)
│   ├── child_process.py    How to spawn pipeline steps in source vs frozen (PyInstaller) builds
│   ├── credentials.py      Saved Gemini API key management
│   ├── lighting_config.py  Shared lighting model: resolves presets/custom settings (used by main, API, Blender)
│   ├── lighting_presets.json  THE lighting presets (copy lives at web/lib/viewer/lightingPresets.json)
│   ├── cad/dwg.py          Optional DWG→DXF via an installed ODA File Converter / LibreDWG dwg2dxf
│   ├── scene_analyzer.py   CLI wrapper around the vision pipeline
│   ├── style_generator.py  Legacy Gemini text styling (colours only)
│   ├── video_stitcher.py   Frames → walkthrough.mp4 (ffmpeg / OpenCV)
│   ├── glb_validate.py     Checks the exported GLB against building.json
│   └── dxf_extractor.py    Legacy extractor (kept for compatibility)
├── web/                    Next.js 15 frontend (wizard, projects, dashboard, compare, viewer, settings)
├── desktop/                Tauri 2 shell (Rust) + PyInstaller spec + build.ps1 for the Windows installer
├── docs/                   27 design/spec documents (see section 11)
├── tests/                  pytest suite (1705 tests) + tests/corpus (79 drawings with ground truth) + tests/fixtures
├── tools/corpus/           Scripts that built and evaluate the corpus (IFC→DXF, ResPlan→DXF, site composer)
├── data/                   Intermediate JSON from the last CLI run (building.json, geometry.json, scene_graph.json …)
├── output/                 Deliverables from the last CLI run (model.glb, scene.blend, walkthrough.mp4, diagnostics/)
├── projects/               (git-ignored) per-project workspaces created by the wizard/API
├── uploads/                DXFs uploaded through the one-shot /api/generate endpoint
├── reference_images/       Example interior photos used by the vision/evaluation stages
└── test_floorplan.dxf, test_complex.dxf   Small sample plans (main.py's default input is test_floorplan.dxf)
```

---

## 2. Prerequisites and setup (Windows, from a fresh clone)

1. **Python 3.10+** (3.10.9 is what this machine uses) and
   `pip install -r requirements.txt`.
2. **Blender 4.2+** (developed on 5.0). Found automatically (standard install
   folders, newest first); override with `python main.py plan.dxf --blender <path>`
   or the `ARCHX3D_BLENDER` environment variable (issue B1, resolved).
3. **Node 22** for the web app: `cd web && npm install`.
4. **ffmpeg** on PATH for walkthrough video stitching (optional; OpenCV fallback).
5. **Optional:** `GEMINI_API_KEY` environment variable, or save the key in the
   web app's Settings page, for AI furnishing from reference photos.
6. **Optional (desktop installer only):** Rust toolchain + MSVC build tools; run
   `.\desktop\build.ps1` (see `docs/DESKTOP.md`).

---

## 3. Architecture and data flow

```
DXF ──► Step 1  modules/recon  (deterministic, CPU, offline, the only step whose failure stops the build)
         read + classify entities → resolve units → opening evidence → walls
         → structures → openings → rooms → buildings & storeys → validate
         ──► data/building.json   (authoritative 2D building model)
         ──► data/geometry.json   (projection of it for vision/furnishing/viewer)
    ──► Step 2  (optional) vision: modules/scene_analyzer.py + modules/vision → data/scene_graph.json
                 or legacy text styling modules/style_generator.py → data/styling.json
    ──► Step 3  Blender (headless): modules/blender_generator.py + blender_build.py + modules/blender/*
                 walls/floors/ceilings/openings, furniture, materials, lighting rig, cameras
         ──► output/model.glb (+ KHR_lights_punctual lights, extras.archx3d room manifest)
         ──► output/scene.blend, output/preview/* (evaluation renders)
    ──► Step 4  modules/video_stitcher.py: output/frames → output/walkthrough.mp4
    ──► Step 5  (optional, --evaluate) modules/evaluation → output/evaluation/
    ──► Step 6  (optional, --refine)   modules/planner + modules/optimizer → output/refinement/
```

Web / desktop flow (wizard): upload DXF → (optional) upload photos → *analyse*
(recon + vision or deterministic furnishing) → *review & edit* detections →
*generate* (runs `main.py --use-scene-graph` against the project's staged data)
→ open the **viewer** on `/api/projects/{id}/model.glb`.


---

## 4. Reconstruction engine and CAD/DXF handling (`modules/recon/`, `modules/cad/`)

**Entry point:** `modules/recon/pipeline.py#reconstruct(path, wall_height=, user_scale=, diagnostics_dir=)`
returns a `Drawing` IR (`modules/recon/ir.py`), or raises `ReconstructionError(stage, failures)`
when the drawing does not describe a building (a *refusal*: deliberate and clean).
CLI: `python -m modules.recon.pipeline plan.dxf building.json --diagnostics diag/`.

**Stages** (in order, each in its own module): `read.py` (ezdxf read, block/INSERT
explosion incl. nested/mirrored/MINSERT, OCS→WCS, curve flattening) → `classify.py`
(every entity = building vs documentation, by layer vocabulary *and* geometry) →
`units.py` (unit resolved from the drawing's own evidence; `$INSUNITS` is one vote,
not the answer) → `evidence.py` (door/window evidence: blocks, arcs, gaps) → `walls.py`
(double lines / polylines / centre lines / hatches → wall systems with measured
thickness) → `structure.py` (separates the sheet into structures) → `openings.py`
→ `topology.py` (rooms from wall topology, shapely) → `levels.py` (buildings vs
storeys from plan titles, layer level tokens, block designations; `AMBIGUOUS`
instead of guessing) → `validate.py` → `compat.py` (projects `geometry.json`).
`diagnostics.py` writes the per-stage SVG/JSON bundle, on failure as well as success.

**Outputs.** `data/building.json` (authoritative). Top-level keys: `schema_version,
source_path, units, origin_offset, bounds_min, bounds_max, north_deg,
default_wall_height, level_structure, review, unassigned, buildings[] (id, name,
designation, evidence, confidence, warnings, validation, levels[] …), warnings,
stats, validation, timings, source_evidence, summary`. `data/geometry.json` is a
projection for the vision/furnishing/viewer stages: `metadata, walls, rooms,
openings, footprint, footprint_parts, source_evidence, cad`. Validation status is
`VALID`, `VALID_WITH_WARNINGS`, `AMBIGUOUS` (built exactly as drawn, flagged for
review), or a refusal.

**Measured this session (robustness sweep, 2026-09-30).** Driver:
`scratchpad/recon/driver.py`, which runs `reconstruct()` + `to_json` + `write_geometry_json`
+ a JSON round-trip for each file in its own subprocess, with a 120–180 s timeout.

| Set | Files | Reconstructed | Clean refusal | Crash | Hang |
|---|---|---|---|---|---|
| `tests/corpus/*` (residential 22, apartment 12, multistorey 5, multibuilding 5, siteplan 5) | 49 | 49 | 0 | 0 | 0 |
| `tests/fixtures/**` (plans, doors, multi, real, apartment) | 33 | 33 | 0 | 0 | 0 |
| `tests/fixtures/failures/` (designed to be refused) | 14 | 4 | 10 | 0 | 0 |
| repo root, `uploads/`, `projects/*` | 9 | 9 | 0 | 0 | 0 |
| **Total existing drawings** | **105** | **95** | **10** | **0** | **0** |
| New adversarial drawings (`scratchpad/adv/gen.py`) | 30 | 24 | 6 | 0 | 0 |

(The README's "79-drawing corpus" counts drawings with ground truth across
`tests/corpus` and the fixtures; the sweep simply ran every `.dxf` it could find.)

- Status of the 95 successes: 48 `VALID`, 42 `VALID_WITH_WARNINGS`, 5 `AMBIGUOUS`. None had 0 rooms.
  Slowest: `bsc_esplanades_A.dxf` 33 s, `sba.dxf` 22 s, `bsc_clinic_B.dxf` 21 s. Typical is under 2 s.
  Results are deterministic: the same files give the same counts on re-run.
- All 10 refusals are intended: empty, dimensions/text/furniture only, disconnected
  lines, corrupt, DWG renamed `.dxf`, unsupported entities, incomplete walls, degenerate.
- The adversarial set **reconstructed correctly** for: R12, binary DXF, mm/cm/inch/feet/unitless
  units (the unit was resolved correctly every time), UTM-scale offsets (5e6), walls inside nested
  rotated+mirrored blocks, MINSERT, bulged polylines, a circular house, a courtyard, duplicated
  centre lines, 50 zero-length lines, self-intersecting polylines, OCS extrusion (0,0,-1),
  elevated 3D polylines, hatch-only walls, splines/ellipses, everything on layer `0`,
  Hindi/Chinese room names, and a unicode filename with spaces. Two titled storeys on one
  sheet were detected as 2 levels.
- Adversarial **refusals**: a plan drawn only in **paper space** (issue R1); a 30×30 grid
  of double-line walls that cross *untrimmed* (issue R2, an unusual drafting style); a 1 cm "house"
  (correct to refuse); a text file, a 0-byte file and a truncated DXF (all correct, with clean messages).
- The error for a DWG renamed to `.dxf` says the file is "not a readable DXF (Invalid group
  code …)". It does not say the file is actually a DWG (issue D2).

## 5. Blender generation (`modules/blender_generator.py`, `blender_build.py`, `modules/blender/*`)

`main.py` Step 3 runs `blender --background --python modules/blender_generator.py`.
The child finds its data through `ARCHX3D_BASE_DIR` (the optimiser's working copy), else
`ARCHX3D_DATA_ROOT` (desktop or any isolated run), else the repo. The flow in
`blender_generator.main()`:
1. Load config, building, scene graph and styling.
2. Materials: graph finishes take precedence over legacy styling, which takes precedence over defaults.
3. `blender_build.build()` extrudes every storey of every building: walls at their measured
   thickness, floor slabs on the footprint, room floors, ceilings, and openings cut as holes
   with glazing and door leaves.
4. Furniture and architecture from the scene graph, if there is one.
5. **Lighting** (see section 8).
6. Render settings, then the camera orbit, then storey transforms.
7. `export_scene()`: GLB via the glTF exporter with `export_lights=True`, plus the
   `extras.archx3d` scene manifest from `modules/blender/metadata.py#scene_manifest` and
   per-node `archx3d_kind`/`archx3d_room` extras.
8. Evaluation previews, only when the graph has viewpoints.
9. Frame rendering unless `ARCHX3D_SKIP_RENDER=1`; `video_stitcher.py` then assembles
   `walkthrough.mp4`.

**Measured this session.** Real Blender 5.0 builds, `python main.py <dxf> --offline --skip-render`,
each in its own `ARCHX3D_DATA_ROOT`:

| Build | Result | Time | Walls / rooms / doors / windows | GLB |
|---|---|---|---|---|
| test_floorplan.dxf | OK | 14.6 s (cold) | 5/2/0/0 | 15.8 KB |
| test_complex.dxf | OK | 4.7 s | 15/5/1/0 | 39 KB |
| fixtures/apartment.dxf | OK | 4.7 s | 9/6/4/6 | 52 KB |
| corpus residential res_00421_C | OK | 4.7 s | 35/9/6/12 | 110 KB |
| corpus apartment apa_00749_C | OK | 4.4 s | 17/8/7/9 | 82 KB |
| corpus multistorey bsc_duplex_A (2 storeys) | OK | 4.6 s | 30/19/14/14 | 173 KB |
| corpus multibuilding composed_houten_A (3 bldgs) | OK | 4.8 s | 68/22/19/23 | OK |
| corpus siteplan (first file) | OK | 4.7 s | 60/18/17/22 | OK |
| fixtures/real/final_plan_19th_may (2 storeys) | OK | 5.2 s | 56/20/13/25 | 216 KB |
| corpus bsc_clinic_B (253 rooms) | OK | 14.1 s | 602/253/234/67 | 2.19 MB |
| test_floorplan.dxf **with rendering** | OK | 59.2 s | 5/2/0/0 | + walkthrough.mp4 245 KB (EEVEE, 960×540) |

- All 11 builds exited 0, with walls built and openings cut. A sampled video frame shows the
  building correctly (not black), though it is lit flatly.
- **Every CLI build has `rooms: []` in the GLB manifest** (issue B2). The viewer's minimap,
  room navigator and room-aware spawn get nothing for CLI or one-shot `/api/generate` builds.
- **Every CLI build uses the generic 3-point rig** (`setup_lighting`: key SUN 3.0, fill
  AREA 50 W, rim POINT 200 W). The exporter drops the AREA light
  (`WARNING: Unsupported light source AREA`). The SUN is exported as a directional light
  of **2049 lux**, which the web viewer does not rescale (issue L1).
- A wizard build of the same `apartment.dxf` (no photos) comes out furnished: 19 furniture,
  13 decor and 3 appliances, with 19 luminaires exported as point/spot lights of 978–1902 cd,
  6 rooms in the manifest, and no directional light. CLI and wizard builds therefore differ substantially.

## 6. Vision, furnishing and review (`modules/vision/`, `modules/furnish/`, `semantic/`, `registration/`)

This is the optional Gemini-based enrichment: `scene_analyzer.py` → `vision/pipeline.py#analyse(images,
geometry, PipelineConfig)` → tiling, prompts, VLM (`vision/vlm.py`: google-genai with a
legacy fallback), response cache in `.cache/vision`, fusion, room segmentation, catalogue
(`vision/catalog.py`), validation → `data/scene_graph.json`.
- Top-level keys: `schema_version, rooms, room, walls, floor, ceiling, ceiling_type,
  openings, architecture, lights, objects, relationships, viewpoints, provenance, diagnostics`.
- An object has `id, category, label, group, room_id, position, rotation_z, dimensions,
  scale, support, …, locked`.
- A light has `id, kind, room_id, position, mounting, color_temperature_k, power_w, size, …`.

**With no images**, `analyse([], geometry)` furnishes every room deterministically from its
drawn type, with no AI and no network. This was measured working in the live wizard run.
Review and editing go through `vision/review.py#build_review / apply_edits` and
`vision/recheck.py#recheck`. Credentials live in `modules/credentials.py`: the `GEMINI_API_KEY`
environment variable takes precedence over a key saved through the API. No code loads the
repo's `.env` file. This session made no network AI calls, so the real API path was not exercised.

## 7. API server and desktop app (`server.py`, `modules/project_api.py`, `desktop/`)

**Endpoints:**
- Projects: `POST /api/projects` (DXF upload), `GET /api/projects`, `GET /api/projects/{id}`.
- Images: `POST /api/projects/{id}/images`, `DELETE /api/projects/{id}/images/{name}`.
- Analysis and review: `POST /api/projects/{id}/analyse` → job, `GET /api/projects/{id}/review`,
  `POST …/edits`, `POST …/validate`.
- Generation: `POST …/generate` → job, `GET …/model.glb`.
- Jobs: `GET /api/jobs/{job_id}` (poll).
- System: `GET /api/health`, `GET|PUT|DELETE /api/settings/api-key`.
- One-shot: `POST /api/generate` (synchronous).
- Static files: `/output/*`, `/projects/*`.

Jobs are in-process (`JobRegistry`) and are lost on restart. A wizard generation stages the
project's data into the shared `data/` and `output/` under `_GENERATION_LOCK`, runs
`main.py --use-scene-graph`, and copies the results back.

**Measured this session** (live uvicorn on 127.0.0.1:8765, isolated data root). Startup was OK.
The full wizard flow worked: create → analyse (5 events, READY_FOR_REVIEW) → review → generate
(COMPLETED in 4.1 s) → `model.glb` returned 200 (350 KB). Hostile inputs:
- Non-DXF, empty DXF and `.dwg` uploads → 400 with clear messages.
- `..%2F` traversal in ids or filenames → 404, or reduced to the basename. `../../evil.jpg`
  was saved as `evil.jpg` inside the project, which is safe.
- A `.exe` image → rejected with a reason. Unknown job → 404. Generate before analyse → 400.
- A corrupt DXF → the job FAILED with a readable message. A body of `[1,2]` → 422.

Problems found: issues A1–A3 below.

**Desktop.** The Tauri 2 shell (`desktop/src-tauri/src/lib.rs, backend.rs, blender.rs`) picks a
free port and spawns the PyInstaller backend (`desktop/backend_main.py`, spec
`archx3d-backend.spec`) with `ARCHX3D_HOST/PORT/DATA_ROOT`. It serves the static `web/out`
export in WebView2. Frozen child steps re-invoke the backend with `--child <module>`
(`modules/child_process.py`). `blender.rs#find()` locates Blender, but the path is **not
passed** to the backend (issue B1). The installer build was not run this session.

## 8. Web app, viewer and lighting (`web/`)

The web app is a Next.js 15 static export (`output: "export"`) on React 19, r3f 9, drei 10 and three r185.
Routes:
- `/`
- `/new`: the wizard (DropZone → images → analyse → ReviewStep/RoomEditor/PlanMap/Inspector → generate)
- `/projects`, `/dashboard`, `/compare`
- `/viewer?project_id=|job_id=`
- `/settings` (API key), `/docs`
- `/generate?job_id=` (see issue W1)

The viewer (`components/viewer/*`) has walk and orbit cameras, BVH collision, roof detection,
view modes, a room navigator and minimap driven by the GLB manifest, auto-quality, and a
settings store in `lib/viewer/settings.ts` (validated, persisted in localStorage).

**Measured:** `npm run typecheck` clean; `npm test` 164/164; `npm run build` clean, with 10
static routes and no warnings.

**Lighting now:** see the work-log entries "Lighting feature" and "Lighting in the web
viewer", and `docs/VIEWER.md` §9a. In short: one shared model (`modules/lighting_config.py` +
`lighting_presets.json`) drives both the Blender build and the viewer. The viewer's Lighting
panel (**L**) has presets and live controls; the GLB's own lights are rendered through a
12-lamp proxy pool.

**Lighting as it existed before this work:**
- *Blender:* with a scene graph, `modules/blender/lighting.py#build` makes a sun (only when
  the daylight direction is known), a world sky, and per-luminaire fixtures from catalogue
  photometry. Without usable graph lighting it falls back to the generic 3-point rig (section 5).
- *Viewer (`Lighting.tsx`):*
  - An HDRI environment (10 local presets in `web/public/hdri`), used for reflections only.
  - ACES tone mapping with an exposure control.
  - `ambientLight` at ambient×0.4.
  - One shadow-casting directional "sun" at a fixed offset, intensity 1.15.
  - The GLB's point and spot lights are rescaled cd→W by `lib/viewer/lights.ts`.
    **Directional lights are not rescaled**, and the file comment wrongly says the generator exports none.
- *User control:* only the environment preset, exposure, ambient intensity and shadows. There
  was no shared lighting model between Blender and the viewer, and no way to choose the
  build's lighting.

---

## 9. Known issues (tracker)

Severity: **P0** blocking/correctness · **P1** important · **P2** improvement.
Status: OPEN / IN PROGRESS / RESOLVED. Resolved items stay listed.

| ID | Sev | Where | Issue | Evidence | Status | Planned fix |
|---|---|---|---|---|---|---|
| B1 | P0 | `main.py` `BLENDER_EXECUTABLE_PATH`; `desktop/src-tauri/src/lib.rs` | The Blender path is hard-coded to the 5.0 default, and `renderer.blender_executable()` (which honours `ARCHX3D_BLENDER`) is unused. The desktop shell finds Blender but never exports `ARCHX3D_BLENDER` to the backend | Code read: any other install path fails Step 3 | **RESOLVED** | `main.resolve_blender()` → `render.renderer.blender_executable()`; new `--blender` flag; search adds Program Files (x86) + Steam, sorted by numeric version; desktop passes `ARCHX3D_BLENDER`. Tests: `tests/test_blender_discovery.py` (9). Real builds verified (see work log) |
| B2 | P1 | `modules/blender/metadata.py#scene_manifest` | The GLB manifest has `rooms: []` whenever there is no scene graph (all CLI and `/api/generate` builds) | 11/11 CLI GLBs had 0 rooms; the wizard GLB had 6 | **RESOLVED** | `scene_manifest(..., building=)` lists rooms from building.json; manifest v1.2; tested |
| L1 | P1 | `blender_generator.py#setup_lighting`; `web/lib/viewer/lights.ts` | In the fallback rig, glTF export drops the AREA light, and the SUN is exported at 2049 lux and passed to three.js unscaled | Exporter warning in 11/11 logs; GLB inspection | **RESOLVED** | Blender `build_from_settings` (no AREA, sun from shared model); viewer `LightRig` hides file lights and uses the viewer sun from manifest lighting (old GLBs: lux converted). Verified in headless Chrome |
| L2 | P1 | Lighting overall | No user control over lighting beyond exposure, ambient and HDRI; no common model between Blender and the viewer | Code read | **RESOLVED** | Shared model + presets; CLI `--lighting`, wizard `lighting` option, viewer Lighting panel (L). Verified in real Blender renders and headless Chrome |
| D1 | P1 | `project_api.attach_dxf`, `server.py`, `main.py`, web DropZone | `.dwg` is rejected and there is no conversion path | `POST /api/projects` with `.dwg` → 400 | **RESOLVED (needs an external converter)** | New `modules/cad/dwg.py`: optional DWG→DXF through ODA File Converter or LibreDWG `dwg2dxf`; clear refusal when neither is installed. See the work log |
| D2 | P2 | `modules/recon/read.py` | A DWG renamed `.dxf` is reported as "Invalid group code" | Fixture f07 | **RESOLVED** | `read._dwg_version()`: refusal now says "the file is a DWG (AC1032), not a DXF…" |
| A1 | P1 | `server.py#generate_model` | An `async def` runs the blocking `subprocess.run` (up to 15 min), which freezes the event loop so all other requests stall | Code read | **RESOLVED** | Now a sync `def` (runs in FastAPI's threadpool). `create_project` was made sync too, because it may run a DWG conversion |
| A2 | P1 | `server.py#generate_model` | The one-shot build writes the shared `data/`/`output/` without `_GENERATION_LOCK`, so it can corrupt a concurrent wizard build | Code read | **RESOLVED** | Holds `project_api._GENERATION_LOCK`; child output decoded as UTF-8; `cwd=DATA_ROOT` (the writable root) instead of the code root |
| A3 | P2 | `project_api.start_analysis/start_generation` | Option types are not validated: `{"wall_height":"tall"}` is accepted (200), then the job FAILS with "could not convert string to float" | Live test | **RESOLVED** | `project_api._check_options` → 400 before any job starts |
| W1 | P2 | `web/app/generate`, `hooks/useJobStream.ts` | `/generate?job_id=` opens SSE `/api/jobs/{id}/stream`, which the server does not implement; nothing links to the page | grep + server.py | **RESOLVED (session 2)** | `GET /api/jobs/{id}/stream` (SSE replay + follow) and `GET /api/jobs/{id}/model.glb`; verified live with curl and headless Chrome. The wizard still polls; nothing links to `/generate` yet |
| P1 | P0 | `main.py` Step 3 | Blender exits 0 when its script raises, so a crashed build logged SUCCESS; a stale `output/model.glb` was then served as the new result | `blender -b --python crash.py` → rc 0 | **RESOLVED (session 2)** | `--python-exit-code 1`; stale outputs removed before Step 3; missing/unreadable GLB exits 1; GLB export failure exits 1 |
| P2 | P1 | `main.py`, `modules/glb_validate.py` | README promised the GLB is checked against `building.json`; nothing called the validator | grep | **RESOLVED (session 2)** | Runs after Step 3; writes `output/glb_validation.json` |
| P3 | P1 | `server.py#generate_model` | Upload filename joined as given: a name with `..` components wrote outside `uploads/` | Code read | **RESOLVED (session 2)** | Basename + filename-safe characters only |
| P4 | P1 | `server.py#generate_model` | With a Gemini key set, every one-shot upload was furnished from the sample `reference_images/` (unrelated photos sent to the API, +3 min) | Live run | **RESOLVED (session 2)** | One-shot passes `--skip-vision` |
| P5 | P1 | `modules/video_stitcher.py` | Hard-coded 30 fps (config says 24); `mp4v` codec does not play in browsers; unopened writer still reported success | ffprobe | **RESOLVED (session 2)** | fps from `render.fps`; ffmpeg H.264 preferred, OpenCV fallback; failures keep the frames and exit 1 |
| P6 | P2 | `modules/project_api.py` | `scale`/`wall_height` given at analysis were dropped at generation; analysis assumed 2.7 m and 3.0 m for one storey | Code read | **RESOLVED (session 2)** | `manifest.analysis_options` → `main.py --scale/--wall-height`; default from config.json |
| P7 | P1 | `modules/blender_generator.py` | glTF drops AREA lights: 11 of 19 luminaires of a furnished build never reached the viewer | Exporter warnings; GLB light count 9 → 20 | **RESOLVED (session 2)** | AREA exported as POINT (×2 power) for the GLB only; `.blend` keeps AREA |
| P8 | P2 | `modules/blender_generator.py#render_frames` | The walkthrough video showed only the ceiling slab from outside | Extracted frames | **RESOLVED (session 2)** | Ceilings hidden and orbit raised for the frames only (`render.hide_ceiling`) |
| R1 | P2 | `modules/recon/read.py` | A plan drawn only in paper space → "no usable geometry" | Adversarial a09 | **RESOLVED** | `read.py`: if model space has no line work, read the paper-space layout with the most entities (warning names it); model space still preferred. Tests + sweep: a09 now 5 walls/2 rooms, 105 existing drawings unchanged |
| R2 | P2 | `modules/recon/walls.py` | Double-line walls that cross untrimmed (a grid) are refused | Adversarial a26 | OPEN (limitation) | Document it; revisit if real drawings show this |
| W2 | P1 | `web/components/viewer/RoofManager.tsx` | Ceiling never hidden when the viewer opens with the roof hidden (persisted Interior mode / roof toggle) | Headless Chrome probe: `Ceiling visible=true` in Interior mode | **RESOLVED** | `needsApply` ref applies state once per model |
| A4 | P2 | `server.py#get_model` | `project_id` not passed through `_safe_project_id`; `..\..` can reach any `<dir>/output/model.glb` outside projects/ | Code read | **RESOLVED** | `get_model` validates with `_safe_project_id`; test `test_input_hardening.py` |
| H1 | P2 | Repo | ~500 generated frames under `output/sequence/`, a 14 MB `model.glb` at the root, and `ezgif-*` frames are tracked in git although they are generated/gitignored | `git ls-files` | OPEN | Leave as is (removing them is a history decision for the owner) |

## 10. What to do next (prioritised from the measurements)

Everything P0/P1 found in session 1 is resolved (see the tracker). Remaining, in order:

1. **P1 — Verify DWG with a real converter.** Install ODA File Converter (or LibreDWG),
   run `python main.py some.dwg --offline --skip-render` and a wizard upload of a `.dwg`.
   Only stand-in converters were tested (see the DWG work-log entry). If ODA's CLI
   differs from what `modules/cad/dwg.py#_run_oda` sends
   (`<in> <out> ACAD2018 DXF 0 1 plan.dwg`), fix it there.
2. **P1 — Build and smoke-test the desktop installer** (`.\desktop\build.ps1`). `cargo check`
   passes, but the frozen bundle was not rebuilt this session. Check in the installed app:
   - Lighting presets load: `lighting_config._presets_path` falls back to `_MEIPASS/modules/`.
   - `ARCHX3D_BLENDER` reaches the backend.
   - A DWG upload gives the "install a converter" message.
3. **P2 — W1:** implement SSE `GET /api/jobs/{id}/stream`, or delete the orphaned
   `/generate` page and `hooks/useJobStream.ts`.
4. **P2 — Lighting polish:**
   - Tune `lighting_config.room_lamp_power` (25–150 W) if CLI builds look too bright in the
     viewer's Night preset.
   - Consider exporting spot lights' cone, since the viewer stands them in with point lights.
   - Consider AREA→POINT companions for graph luminaires the catalogue maps to AREA, because
     glTF drops AREA lights.
5. **P2 — Optional `main.py --furnish`** to give CLI builds the wizard's deterministic
   furnishing. The default was not changed, because it is public CLI behaviour.
6. **P2 — R2:** double-line walls that cross untrimmed are refused. Revisit only if real
   drawings show it.
7. **P2 — Repo hygiene (H1):** generated frames and GLBs are tracked in git. Removing them is
   a history decision for the owner.

---

## 11. Documentation index

See `README.md` → "Documentation" for the full list. The most important:
- `docs/RECONSTRUCTION.md` (engine) and `docs/CORPUS_REPORT.md` (measured accuracy)
- `docs/VIEWER.md` (viewer) and `docs/DESKTOP.md` (desktop app)
- `docs/APPEARANCE.md` (Blender materials/lighting)
- `docs/ENGINEERING_PRINCIPLES.md` and `docs/DESIGN_GUIDELINES.md` (house rules)
- `docs/ROADMAP.md` (long-term plan). This is aspirational: much of it describes a target
  architecture, not the current code.

House style to follow when changing code:
- Long explanatory module docstrings that state *why*.
- No silent failure: refuse with diagnostics rather than build something wrong.
- Tests accompany every behaviour change.
- The frontend keeps the DOM/scene file boundary and validates everything it reads from storage.

---

## 12. Work log

### Session 1 — 2026-09-30

- Verified the baseline: 1636 Python tests pass (14 skipped), web typecheck clean,
  164 web tests pass.
- Created this `info.md`.
- Launched a parallel multi-agent investigation. **It was interrupted** when the session
  ended about 2 minutes in. The agents returned nothing except a completed recon sweep file.

### Session 1 continuation — Investigation completed (inline, measured)

- Re-did the investigation directly:
  - Recon sweep over 105 existing drawings plus 30 new adversarial ones: 0 crashes, 0 hangs.
  - 11 real Blender 5.0 builds, including one full video render: all OK.
  - Live API server test, including hostile inputs.
  - Production web build: clean.
- Findings are recorded in sections 4–9. No code changed in this stage.
- Scripts and results are in the session scratchpad (not in the repo):
  `recon/driver.py`, `recon/worker.py`, `adv/gen.py`, `blender/run_one.sh`, `blender/glbinfo.py`.

### Session 1 continuation — Fix B1: Blender discovery (RESOLVED)

- **Changed:** `modules/render/renderer.py`: new `blender_candidates()`, and
  `blender_executable()` now searches explicit → `ARCHX3D_BLENDER` → Blender 5.0
  default → `PATH` → `Program Files\Blender Foundation\Blender *`, `Program Files (x86)`,
  Steam, macOS and Linux paths, sorted newest-first **numerically**.
  `main.py`: `BLENDER_EXECUTABLE_PATH = ""` (the name is kept for scripts), plus a new
  `resolve_blender()` and a `--blender PATH` flag. If a *requested* path does not exist,
  that is an error (the build is never silently switched to another install). "Not found"
  lists every place searched and how to fix it.
  Desktop: `lib.rs` finds Blender *before* starting the backend. `backend.rs#Backend::start`
  gained a `blender` parameter and exports it as `ARCHX3D_BLENDER`. `blender.rs` sorts
  versions numerically. README prerequisites were updated.
- **Why:** issue B1. Any Blender outside the one hard-coded path failed Step 3, including
  on the desktop app, which had already found a different install.
- **Tests:** new `tests/test_blender_discovery.py` (9 tests: numeric ordering, env
  precedence, none-found, candidate order, no hard-coded path in main.py, main uses the
  shared search, explicit path, missing requested path reported, not-found message).
  `pytest tests/test_blender_discovery.py tests/test_render_blender.py tests/test_offline.py`
  → 15 passed, 9 skipped (the skipped ones are the real-render tests gated by the suite).
  `cargo check` on `desktop/src-tauri` → OK (35.7 s).
- **Real end-to-end** (`main.py test_floorplan.dxf --offline --skip-render`):
  auto-discovery → rc 0; `ARCHX3D_BLENDER` set → rc 0; `--blender C:\nope\blender.exe`
  → rc 1 with "Blender not found at the requested path"; Blender reached through a
  junction at a non-standard path (`scratchpad\b1\Tools\My Blender\blender.exe`) → rc 0, GLB written.
- **Gotcha for the next agent:** Python on Windows writes CRLF in text mode. Some files in
  this repo are LF in git (e.g. `desktop/src-tauri/src/*.rs`), and others are CRLF
  (`main.py`, most of `modules/`). Check `git ls-files --eol <file>` and preserve the
  existing ending (use `newline=''` or the Edit tool), or `git diff` shows whole-file rewrites.

### Session 1 continuation — DWG support (D1, D2) and one-shot API fixes (A1, A2)

**What is realistically possible.** DWG is Autodesk's undocumented binary format, and
there is no reliable Python DWG reader (ezdxf reads DXF only). So ArchX3D does **not**
claim native DWG support. A DWG is converted to DXF by an external converter installed
on the user's machine, and the unchanged DXF pipeline continues from there:
`.dwg → converter → .dxf → recon.reconstruct`. DXF input never touches this code.

- **New `modules/cad/dwg.py`:**
  - `dwg_version()`/`is_dwg()` detect DWG by *content* (the `AC10xx` tag), not by name.
  - `find_converter()` checks, in order: `ARCHX3D_DWG_CONVERTER` (an explicit path; its
    kind is decided from the file name) → `ODAFileConverter` on PATH → ezdxf's configured
    ODA path → `C:\Program Files\ODA\ODAFileConverter*` → LibreDWG `dwg2dxf` on PATH.
  - `convert_to_dxf()` runs ODA with folder arguments
    (`<in> <out> ACAD2018 DXF 0 1 plan.dwg`, window hidden) or `dwg2dxf -y -o out in`, with
    a 300 s timeout. It checks that the output exists, is non-empty, and looks like a DXF.
    Otherwise it raises `DwgConversionError` with an actionable message.
  - `converter_status()` reports availability. `INSTALL_HELP` tells the user to install
    ODA or LibreDWG, set `ARCHX3D_DWG_CONVERTER`, or "Save As > DXF".
  - Everything runs locally: no drawing is uploaded anywhere.
- **Integration:**
  - `main.py` converts a DWG input (by content) into `data/<name>.converted.dxf` before
    Step 1, and exits 1 with the message if conversion is impossible.
  - `project_api.attach_dxf` accepts `.dxf`/`.dwg` and converts **at upload**, recording the
    original under `manifest.dxf.source = {filename, bytes, format: "dwg", version, converter}`.
    With no converter it gives a 400 with the instructions and deletes the stored original.
  - `server.py`: `/api/generate` accepts `.dwg`. New `GET /api/capabilities` →
    `{formats, dwg: {available, converter, path, help}, blender: {available, path}}`.
  - The web wizard DropZone now accepts `.dxf,.dwg`, with an updated hint.
  - `desktop/archx3d-backend.spec` adds the hidden import `ezdxf.addons.odafc`.
  - `modules/recon/read.py#_dwg_version`: a DWG named `.dxf` is refused with
    "the file is a DWG (AC1032), not a DXF: …" instead of "Invalid group code" (D2).
- **A1/A2 (one-shot API):** `server.py#generate_model` and `#create_project` are now sync
  `def`s, so FastAPI runs them in its threadpool instead of blocking the event loop.
  `generate_model` holds `project_api._GENERATION_LOCK`, decodes child output as UTF-8,
  and runs with `cwd=DATA_ROOT`.
- **Tests:** new `tests/test_dwg.py`, 17 tests, all passing. They use *stand-in converter
  executables* (`.cmd` shims running a Python script that honours each real tool's
  command line and copies a known DXF into place). Covered: detection, status, no
  converter, non-DWG input, a named converter that is missing, the ODA route, the
  LibreDWG route, converter exit≠0 / no output / garbage output, the engine's DWG
  message, API upload without a converter (400, original removed, manifest unchanged),
  API upload with a converter (manifest `source` recorded), DXF upload unchanged, and
  other extensions refused.
- **Real CLI runs** (`main.py "<scratch>\My House.dwg" --offline --skip-render`):
  - No converter → rc 1 with the install instructions.
  - Stand-in LibreDWG via `ARCHX3D_DWG_CONVERTER` → rc 0: converted, 9 walls / 6 rooms, GLB 51.6 KB.
  - DWG renamed `.dxf` with no converter → rc 1 with the same instructions.
  - DXF regression (`tests/fixtures/apartment.dxf`) → rc 0.
- **NOT verified:** conversion with a *real* ODA File Converter or LibreDWG. Neither is
  installed on this machine, and installing third-party software was out of scope. The ODA
  command line follows ezdxf's `odafc` add-on and ODA's documented CLI. The first real DWG
  run should be watched: `python main.py some.dwg --offline --skip-render`.
- **Licensing:** ODA File Converter is free but proprietary (a separate download from
  opendesign.com; it must not be redistributed inside the installer without ODA's
  terms). LibreDWG is GPLv3 and is invoked as a separate program, not linked. Neither is
  bundled.
- **Live API run (done afterwards):**
  - With no converter: `GET /api/capabilities` → `formats: [".dxf"]`, `dwg.available: false`
    plus help. Uploading a `.dwg` → 400 with the instructions. `/api/generate` with a `.dwg`
    → 500 whose stderr tail carries the instructions.
  - With the stand-in converter: capabilities → `[".dxf", ".dwg"]`. Upload → 200 with
    manifest `dxf = {filename: "My_House.converted.dxf", source: {format: "dwg",
    version: "AC1032", converter: "libredwg"}}`. Then analyse → READY_FOR_REVIEW,
    generate → COMPLETED, and `model.glb` → 200 (350 KB).
  - A3 check: `analyse` with `{"wall_height":"tall"}` → **400** "option 'wall_height' must be
    a number between 1.5 and 20" (A3 RESOLVED, via `project_api._check_options`).

### Session 1 continuation — Lighting feature (L1, L2) and room manifest (B2)

**Design: one shared lighting model, two renderers.**
- `modules/lighting_presets.json` is the canonical preset data. `web/lib/viewer/lightingPresets.json`
  is an identical copy, and `tests/test_lighting_config.py::test_the_viewer_ships_the_same_presets`
  fails if they differ. **Edit the modules/ file, then copy it over the web one.**
- Presets: `daylight` (default), `overcast`, `golden_hour`, `evening`, `night`, `studio`,
  plus the modes `auto` and `custom`.
- Each preset has four blocks:
  - `sun {enabled, azimuth_deg, elevation_deg, strength W/m², temperature_k, softness 0–1}`
  - `sky {strength, temperature_k}`
  - `interior {enabled, power_scale, temperature_k}`
  - `viewer {environment (HDRI preset), exposure, tone_mapping aces|agx|neutral|linear, ambient}`
- Azimuth is a compass bearing clockwise from the drawing's +Y to the sun.
  `viewer_units` = `{sun_per_blender: 0.383, sky_per_blender: 0.35}` converts Blender
  strengths to the viewer's rig. (A 3.0 W/m² sun ↦ 1.15, the viewer's historical sun intensity.)
- `modules/lighting_config.py` (pure Python):
  - `resolve(spec)`: `None`/preset name/dict → complete, clamped settings. It raises
    `LightingError` for unknown presets and malformed values. Any value that *differs* from
    the preset makes it `preset: "custom", based_on: <preset>`.
  - Also `sun_vector(az, el)`, `room_lamp_power(area, scale)` (5 W/m² bounded 25–150 W,
    times scale), `read/write`, `from_config`, `SETTINGS_FILENAME = "lighting.json"`.
  - **`auto`** (the default): if the scene graph recorded an observed lighting environment
    (from photos), the old observed rig is kept unchanged. Otherwise it uses `default_preset`.

**Where a setting comes from** (highest first):
1. `main.py --lighting <preset|file.json>`, written to `data/lighting.json`.
2. The wizard's `POST /api/projects/{id}/generate {"lighting": ...}`. This is validated
   (400 on error), saved as the project's `data/lighting.json` and in `manifest.lighting`,
   and staged for the build. A stale staged copy is always removed first.
3. `config.json` `"lighting"`.
4. `auto`.

`main.py` deletes a stale `data/lighting.json` unless this run supplied one (or it is a
`--use-scene-graph` wizard build).

**Blender (`modules/blender/lighting.py#build_from_settings`, called from
`blender_generator.main` via `load_lighting_settings`):**
- Sky: world background colour and strength.
- Sun: a SUN light aimed by `track_quat` from `sun_vector` (exported as a glTF
  directional light).
- Interior: scene-graph luminaires scaled by `power_scale`, plus **one POINT
  ceiling lamp per enclosed room without a luminaire** (`RoomLight_<room id>`, tagged
  `archx3d_room`, moved onto its storey by `apply_storey_transforms`).
- No AREA lights, because glTF drops them. The old generic 3-point rig (`setup_lighting`)
  now runs only if the appearance modules fail to import. The resolved settings are written
  into the GLB manifest (`extras.archx3d.lighting`).

**B2:** `blender/metadata.py#scene_manifest(..., building=, lighting=)` lists rooms from
`building.json` when there is no scene graph (label as name, storey transform applied,
degenerate rooms skipped). Manifest version is now **1.2** (additive).

**Measured (real Blender 5.0):** `tests/fixtures/apartment.dxf --offline --skip-render --lighting <p>`
for auto/night/golden_hour/studio. All exit 0 with 6 manifest rooms, v1.2.

| Preset | GLB lights |
|---|---|
| auto | directional 2049 lux + 6 room lamps 1049–3572 cd |
| night | no sun, 6 lamps 2517–8572 cd |
| golden_hour | directional 1503 lux + 6 lamps |
| studio | directional 1708 lux only |

Stills rendered from each `scene.blend` (exterior + eye-height interior of the largest room,
EEVEE 640×360):

| Preset | Exterior mean | Interior mean |
|---|---|---|
| auto | 187 | 166 |
| night | 55 | 82 |
| golden_hour | 135 | 121 |
| studio | 195 | 173 |

Every still had **0 % clipped and 0 % black pixels**. Visually: daylight is neutral, night is
dark outside and warm inside, golden hour is amber.

Two bugs were found by these runs and fixed: a preset read back from `lighting.json` came out
as `custom` (now only *differing* values count as overrides), and the night report said
"direction unknown".

**Wizard + DWG + lighting live:** generate with `{"lighting":"disco"}` → 400 listing the
presets; with `{"lighting":"golden_hour"}` → COMPLETED. The GLB had a directional light at
1502.6 lux (= 2.2 × 683), luminaires scaled ×0.8 (1902 → 1522 cd), v1.2 and 6 rooms.

**Tests:** new `tests/test_lighting_config.py`, 22 passing (presets complete, auto semantics,
name normalisation, refusals, clamping, custom/based_on, read-back round trip, config,
sun-vector convention, lamp power, **web/python preset parity**, preset environments exist
in the viewer, manifest rooms from building incl. storey transform, manifest lighting + v1.2).

**Viewer side:** see the next entry.

### Session 1 continuation — Lighting in the web viewer (L1, L2 RESOLVED) + roof bug (W2)

**New / changed files (web):**
- `lib/viewer/lighting.ts` (pure, no three.js):
  - `NAMED_PRESETS` and `presetLabel`.
  - `presetSettings(id, built)`: preset → viewer settings. Lamps are set *relative* to the
    build's `power_scale`, so choosing the preset a model was built with doesn't dim it twice.
  - `modelSettings(built, fileSun)`: "As built". It uses the manifest lighting if present;
    else the old file's directional light converted from lux (÷683 ×0.383, so 2049 lux → 1.149);
    else `LEGACY_LIGHTING` (the viewer's pre-controls look: sun at 129.3°/42.5°, 1.15).
  - Also `lightingEdit` (marks custom), `sunDirection`/`directionToAngles` (Y-up; same convention
    as Python), `kelvinToRgb` (port of `blender/colour.py`), and `nearestIndices` (lamp budget).
- `lib/viewer/lightingPresets.json`: a copy of `modules/lighting_presets.json`.
- `types/viewer.ts`:
  - New settings `lightingPreset` (`model`|presets|`custom`), `sunEnabled/Azimuth/Elevation/
    Intensity/Temperature`, `skyIntensity/Temperature`, `interiorLights/Intensity/Tint/
    Temperature`, `toneMapping` (aces|agx|neutral|linear) and `headlight`.
  - New types `ManifestLighting`, `LIGHTING_PRESET_IDS`, `TONE_MAPPINGS`.
  - `SceneManifest.lighting`.
- `lib/viewer/settings.ts`: defaults (preset `model` + the legacy values, so old models look
  unchanged), bounds and validation for every new field. Same localStorage key; older stored
  objects gain the defaults.
- `lib/viewer/manifest.ts#parseLighting`: all-or-nothing parse of manifest 1.2 lighting.
- `components/viewer/LightRig.tsx` (new, inside the canvas):
  - Moves **every GLB light to render layer 31** (not rendered), so a 250-lamp model cannot
    exceed the fragment-shader uniform limit.
  - Drives a fixed pool of **12 proxy point lights (6 on reduced quality)** placed at the lamps
    nearest the camera, re-chosen every 0.2 s while moving. The pool size never changes, so
    shaders never recompile.
  - Applies on/off, the brightness multiplier and the optional recolour, adds the optional
    headlight, and reports `{lamps, sun}` to the viewer.
  - It doesn't touch `visible` (that belongs to `VisibilityManager`).
- `components/viewer/Lighting.tsx`:
  - The sun is aimed from azimuth/elevation, with its colour from kelvin. It stays mounted at
    intensity 0 when off, so shaders don't recompile.
  - New `hemisphereLight` sky fill, driven by props, not `args`.
  - Tone-mapping operator is selectable, and materials get `needsUpdate` when it changes.
- `components/viewer/LightingPanel.tsx` (new):
  - Preset chips (As built, Daylight, Overcast, Golden hour, Evening, Night, Studio; "Custom"
    shown after any edit).
  - Sections: Sun (on/off, direction, height, strength, colour), Sky and surroundings (sky fill,
    sky colour, HDRI, ambient), Lamps (on/off, brightness, recolour + colour, headlight, "N in
    the model; 12 nearest lit"), Camera (exposure, tone mapping), and "Reset to as built".
- `components/viewer/controls.tsx` (new): `Section/Field/Slider/Toggle`, extracted from
  `SettingsPanel` and shared. `SettingsPanel` lost environment/exposure/ambient, which moved to
  Lighting, and points to it.
- `Toolbar.tsx`: a sun button (shortcut **L**). `Viewer.tsx`: the panel is mutually exclusive
  with Settings/Rooms, the minimap is hidden while it is open, and the "As built" effect
  re-applies the model's lighting while the preset is `model`.

**W2 (pre-existing viewer bug, RESOLVED).** `RoofManager` hid the ceiling only while a fade
was running. A viewer that *opened* with the roof hidden (persisted "Interior" mode or roof
toggle) started with progress == goal, so the ceiling stayed drawn while the toolbar said it
was hidden. Found in the headless-browser run by probing the live scene: `Ceiling visible=true
opacity=1`. Fix: a `needsApply` ref forces one application per loaded model.

**Also fixed:** three r185 deprecation warnings. `PCFSoftShadowMap` is replaced by `PCFShadowMap`
in `RendererSettings`, and the Canvas uses `shadows="percentage"`, because r3f's `true` means
PCFSoft. The remaining console notice, `THREE.Clock` deprecated, comes from react-three-fiber
itself, not from this code.

**Verified in a real browser.** Setup:
- `npm run build`, with the static export served on `localhost:3000` and uvicorn on `:8000`.
- Headless Chrome (SwiftShader WebGL) driven over the DevTools protocol by
  `scratchpad/viewer_test/drive.mjs`. It writes viewer settings to localStorage, loads each
  model, screenshots it, and collects console errors.
- `scratchpad/viewer_test/measure.py` measures the images.
- 4 models: a CLI night build (v1.2), a furnished wizard golden-hour build, the 253-lamp clinic
  (evening), and an **old-format GLB** from before this work (2049-lux sun, no lighting block).

11 cases: As built ×4, daylight, night, studio+AgX, lamps off, headlight+2000 K recolour,
roof-off full, and interior after an orbit drag. Results:
- All 11 loaded.
- **0 exceptions and 0 WebGL/shader errors**, including the 253-lamp clinic.
- **0.0 % clipped pixels** in every case; ≤0.2 % black (night).
- As built applied the exact manifest values (gold: sun 250°/12°, 0.843, sunset HDRI; clinic:
  280°/4°, 0.306, dawn). The old GLB's sun came through as 1.149 (not 2049).
- After the W2 fix, interiors are visible in Interior mode.
- The only console output left is r3f's `THREE.Clock` notice, plus a favicon 404 from the
  test static server.

A first run showed "As built" not applied. That was a **test-harness race** (the previous
case's live page wrote localStorage after injection), fixed by navigating to about:blank
between cases. The product was fine; a per-second trace showed it applied within 1 s.

**Tests:** new `web/tests/lighting.test.cjs`, 23 tests: sun-direction convention and
inversion, kelvin, preset units (3.0 W/m² → 1.149), night, relative lamp scaling, As built
×3, custom marking, lamp budget, settings defaults/migration/hostile values, presets
surviving validation, and manifest lighting parse/absent/damaged. `package.json` pretest
compiles `lighting.ts` with `--resolveJsonModule`.

**Known limitation:** in the viewer a spot lamp is stood in for by a point proxy of the same
intensity. Room lamps from the build are 25–150 W × preset scale; in the viewer the night
preset reads bright (mean 92 on a CLI build, still 0 % clipped). Tune
`lighting_config.room_lamp_power` or the preset's `power_scale` if that is unwanted.

### Session 1 continuation — Wizard lighting choice, adversarial review, final regression

**Wizard:** the review step now has a "Lighting: auto / Daylight / … / Studio" select beside
**Generate 3D model** (`ReviewStep.tsx`). It passes `{lighting}` to `POST …/generate`.

**End-to-end UI test (real browser, `scratchpad/viewer_test/wizard.mjs`).** Headless Chrome ran
the actual wizard:
- It uploaded `tests/fixtures/apartment.dxf` through the file input (whose `accept` is
  `.dxf,.dwg`), clicked "Continue without images" and reached review.
- The select listed `auto,daylight,overcast,golden_hour,evening,night,studio`. It chose Night,
  clicked Generate, and reached the walkthrough step.
- The viewer's As built came out as sun off, night HDRI, sky 0.021. Pressing **L** opened the
  panel with "As built" checked.
- Hostile models: a random-bytes `model.glb` gives the error card "The model could not be
  loaded" (no crash). A GLB with all extras and lights stripped loads normally.
- **0 JS exceptions / console errors.**

**Adversarial review — what was tried and how each was classified:**

| Attack / input | Result | Class |
|---|---|---|
| Malformed / empty / truncated / text-as-DXF / binary DXF / R12 | Clean refusal or correct read (sweeps) | expected |
| Strange units (mm, cm, in, ft, unitless, UTM offsets, 1 cm house) | Resolved correctly; the 1 cm house is refused | expected |
| Missing layers (all on `0`), duplicates, 50 zero-length lines, self-intersections, nested mirrored blocks, MINSERT, splines, hatch-only, OCS -Z, 3D polylines | Reconstructed | expected |
| Plan only in paper space | Was refused → **fixed (R1)** | confirmed bug (robustness) |
| Untrimmed crossing double-line walls (grid) | Refused | limitation (R2), unchanged |
| Huge drawing (253-room clinic) | 21 s recon, 14 s Blender, viewer OK with 253 lamps | expected |
| Blender missing / elsewhere / bad `--blender` | Clear errors; a junction path builds | fixed (B1) |
| DWG without a converter / a renamed DWG / a non-DWG named `.dwg` / converter exit≠0, no output, garbage output | Instructive errors, nothing half-written | fixed (D1/D2) |
| `..\..` in a project id on `model.glb` | Reached files outside `projects/` → **fixed (A4)** | confirmed security bug (low impact: only `*/output/model.glb`) |
| `../../evil.jpg` image name, `.exe` image, `[1,2]` body, bad option types, unknown lighting | Basename / rejected / 422 / **400** | fixed (A3) or expected |
| One-shot build + two wizard builds concurrently | All completed; `/api/health` 2–3 ms throughout; each GLB had its own content | fixed (A1/A2), verified |
| Stale `lighting.json` from another project/run | Removed before staging / by main.py | designed out |
| Lighting config edge cases (NaN, strings, unknown keys, 99× power, −30° elevation, 725° azimuth) | Refused or clamped (tests) | expected |
| Viewer: old GLB (no lighting, 2049-lux sun), no metadata, corrupt GLB, persisted "Interior" mode | Converted / loads / error card / **roof bug fixed (W2)** | W2 was a confirmed pre-existing bug |
| Frozen desktop: presets JSON path under PyInstaller | Would not have been found → **fixed** (`_presets_path` fallback + hidden import) | confirmed by code read (bundle not rebuilt) |

Not changed on purpose:
- `/generate` SSE (W1): the page is orphaned.
- R2.
- The `THREE.Clock` deprecation notice, which comes from react-three-fiber.
- Generated files tracked in git (H1).

**Final regression (all run after the last code change):**
- `python -m pytest tests/ -q` → **1691 passed, 14 skipped** (99 s).
- `cd web && npm run typecheck` → clean. `npm test` → **187/187**. `npm run build` → clean.
- Recon sweep: the 105 existing drawings give **identical** outcomes and counts to the
  pre-change sweep. Of the 30 adversarial drawings only a09 changed (refused → 5 walls/2 rooms).
- `git diff --check` flags only the CR of CRLF files (README, main.py, …), which is those
  files' existing convention. A Python check found **0** real trailing-whitespace lines in
  added code or new files.

---

## Final Session Status

**Implementation summary (session 1):**
1. **Blender discovery (B1):** one search, `render.renderer.blender_executable()`, used by
   `main.py` (plus `--blender`), the preview renderer and the optimiser. It finds versioned
   installs newest-first, numerically. The desktop shell passes its choice as
   `ARCHX3D_BLENDER`.
2. **DWG (D1/D2):** optional DWG→DXF conversion via an installed ODA File Converter or LibreDWG
   `dwg2dxf` (`modules/cad/dwg.py`), in the CLI, the wizard upload and the one-shot API. It
   refuses with instructions when no converter is installed, and the engine names a disguised DWG.
3. **Lighting (L1/L2):** one shared model (`modules/lighting_config.py`,
   `modules/lighting_presets.json`) used by:
   - the Blender build: sky, sun and per-room lamps, exported to the GLB with a manifest
     `lighting` block;
   - the CLI (`--lighting`);
   - the wizard (a select on the review step);
   - the web viewer: a Lighting panel with presets and live sun/sky/lamp/exposure/tone-mapping
     controls, plus a 12-lamp proxy pool that makes 250-lamp models renderable.
4. **Room metadata (B2):** CLI and one-shot GLBs now list their rooms (manifest 1.2).
5. **Paper-space plans (R1).**
6. **API hardening (A1–A4):** no event-loop blocking, generation lock, option validation,
   project-id validation on `model.glb`, and `GET /api/capabilities`.
7. **Viewer roof bug (W2)** and the r185 shadow-map deprecation.

**Files changed:**
- Python: `main.py`, `server.py`, `config.json`, `modules/project_api.py`,
  `modules/render/renderer.py`, `modules/recon/read.py`, `modules/blender_generator.py`,
  `modules/blender/lighting.py`, `modules/blender/metadata.py`.
  New: `modules/lighting_config.py`, `modules/lighting_presets.json`, `modules/cad/dwg.py`.
- Desktop: `desktop/archx3d-backend.spec`, `desktop/src-tauri/src/{backend,blender,lib}.rs`.
- Web:
  - Changed: `web/package.json`, `web/types/viewer.ts`,
    `web/lib/viewer/{settings,manifest,lights}.ts`,
    `web/components/viewer/{Lighting,Scene,Viewer,Toolbar,SettingsPanel,RoofManager,icons}.tsx`,
    `web/components/wizard/{ReviewStep,Wizard}.tsx`.
  - New: `web/lib/viewer/lighting.ts`, `web/lib/viewer/lightingPresets.json`,
    `web/components/viewer/{LightRig,LightingPanel,controls}.tsx`.
- Tests (new): `tests/test_blender_discovery.py` (9), `tests/test_dwg.py` (17),
  `tests/test_lighting_config.py` (22), `tests/test_input_hardening.py` (7),
  `web/tests/lighting.test.cjs` (23).
- Docs: `README.md`, `docs/VIEWER.md` (§9a Lighting), this `info.md`.
- Nothing was committed. All changes are in the working tree on `main`, for the owner to
  review and commit.

**Tests run and results (final):**
- pytest **1691 passed / 14 skipped**. At session start it was 1636 / 14; the +55 are the new
  tests, and there are no regressions.
- web `npm test` **187/187** (start 164), typecheck clean, `npm run build` clean.
- `cargo check` OK.
- Real Blender 5.0: more than 20 builds across the corpus and presets, all exit 0.
- Real browser: 11 viewer cases plus the wizard end-to-end, with 0 exceptions.

**Known remaining issues:** W1 (orphaned `/generate` SSE page), R2 (untrimmed crossing walls),
H1 (tracked generated files). Real-converter DWG and the rebuilt desktop installer are
unverified (see section 10).

**External dependencies:**
- Required: Python 3.10+ with `requirements.txt`, and Blender 4.2+ (tested with 5.0).
- For the web app: Node 22.
- Optional: ffmpeg (video), a Gemini key (AI furnishing), and a DWG converter — ODA File
  Converter (free, proprietary, not bundled) or LibreDWG `dwg2dxf` (GPLv3, run as a separate
  program).

**DWG support status:** implemented as *optional conversion*. It works end to end with a
stand-in converter (CLI and wizard, tested). With no converter it gives clear refusals (tested).
It is **not yet verified against a real ODA/LibreDWG install**.

**Lighting status:** done and verified in real Blender renders (0 % clipped/black on 4 presets)
and in a real browser (11 cases, 253-lamp model, old GLBs), plus the wizard end to end.

**Blender discovery status:** done. Verified: auto-discovery, `ARCHX3D_BLENDER`, `--blender`,
a missing path (clear error), and a non-standard install path. `cargo check` passes for the
desktop hand-off.

**Recommended next step:** install ODA File Converter and run a real `.dwg` through
`python main.py plan.dwg --offline --skip-render`. Then rebuild the desktop installer and
smoke-test lighting, DWG and Blender discovery in the installed app (section 10, items 1–2).

---

### Session 2 — 2026-11-13 (audit, fixes, completion)

Environment changed since session 1: this machine now has **Blender 5.3** (5.0 is gone).
Everything below was verified on 5.3; auto-discovery picked it up with no change.

**Baseline re-verified before any change:** pytest 1691/14 skipped, web typecheck clean,
`npm test` 187/187, `npm run build` clean, 9/9 real-Blender integration tests, real CLI builds
(shell, full render + video, furnished wizard build) all exit 0 on Blender 5.3. `pyflakes`
over all Python: no undefined names (3 cosmetic notes).

**Bugs found and fixed** (tracker P1–P8 and W1 above; tests in `tests/test_pipeline_integrity.py`, 21 tests):
- **P1** crashed Blender script reported as SUCCESS, stale `model.glb` served. `main.py`:
  `--python-exit-code 1` (before `--python`), stale `model.glb/scene.blend/walkthrough.mp4/frames`
  removed before Step 3, missing or unreadable GLB → exit 1. `blender_generator.export_scene`
  exits 1 when the GLB export itself fails (after still saving the `.blend`).
- **P2** `main.validate_glb()` runs `glb_validate` after Step 3 → `output/glb_validation.json`.
  Unreadable GLB is fatal; a geometry mismatch is logged as an error and the file kept.
- **P3** one-shot upload path traversal. **P4** one-shot no longer analyses the sample photos.
- **P5** video: `render.fps`, ffmpeg H.264 (`ARCHX3D_FFMPEG` or PATH) with OpenCV fallback.
- **P6** analysis options persisted and passed to generation; new `main.py --wall-height`
  (travels to Blender as `ARCHX3D_WALL_HEIGHT`).
- **P7** area lights exported as point lights. **P8** walkthrough shows the interior.
- `server.py`: `POST …/edits` returns 400 (not 404) for malformed edits; `python server.py`
  binds 127.0.0.1 instead of 0.0.0.0 (no auth on the API); main.py logs are UTF-8 when piped.
- EEVEE engine name is no longer mislabelled "(legacy)" on Blender 5.x.

**Completion work:**
- **W1**: `GET /api/jobs/{id}/stream` (SSE) + `GET /api/jobs/{id}/model.glb`; `web/lib/api.ts#jobModelUrl`
  points at the job route. `/generate?job_id=<wizard job>` now tracks the job and opens its model.
- **`main.py --furnish`** (section 10 item 5): deterministic furnishing for CLI builds, offline.

**Verified live (real uvicorn on 127.0.0.1:8000 + static export on :3000, isolated data root):**
wizard create → analyse → generate over HTTP; SSE stream followed live to COMPLETED (5.1 s);
job model 200; one-shot `/api/generate` with a `..`-laden filename saved as
`uploads/<ts>_evil_plan.dxf`, full render, H.264 24 fps 120-frame video served; headless Chrome
screenshots of `/viewer?project_id=` and `/generate?job_id=` (which redirected to the job's model).
Note: that one-shot run happened *before* fix P4 and, because `GEMINI_API_KEY` is set on this
machine, it ran the real vision stage on `reference_images/` (166 s, 2 images, 9 objects, 2
viewpoints, previews rendered) — the first real-API run recorded in this file. It worked.

**Still open:** R2 (untrimmed crossing double-line walls), H1 (generated files tracked in git),
DWG with a real ODA/LibreDWG converter (none installed), rebuilding and smoke-testing the desktop
installer (`cargo check` passes; `desktop/dist` holds an older frozen backend that predates
sessions 1–2), legacy root scripts (`walkthrough.py`, `extract_frames.py`, `verify_import.py`,
`create_*.py`) with hard-coded paths, and the walkthrough's flat exposure. Nothing was committed.
