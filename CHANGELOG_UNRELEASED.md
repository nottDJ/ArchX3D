# ArchX3D — unreleased changes (target: 2.2.1)

Changes made during the release-readiness work that began on 2026-11-14.
It was recorded as the local commit `dcc978c` (`checkpoint/2.1.0`) on
2026-12-24; work since then is on `develop/2.1-client-ready`, one commit per
change (see `docs/PROGRESS.md`). The state before this work is preserved as
`refs/recovery/pre-mission-2026-11-14` and under
`.git/archx3d-recovery/2026-11-14-pre-mission/` (see `RELEASE_STATUS.md`).

The version was set to **2.1.0**, not 1.0: an `ArchX3D_2.0.0` installer already
exists and is installed on the development machine, so anything lower would be
a downgrade to the installer.

## Added

### 2.2.1

- **Leaving the 3D viewer crashed the app** ("a client-side exception has occurred")
  when the model had doors or windows that open.
- **The way out of the viewer** could not be clicked while "Click to look around"
  was showing.

### Any house, any drafter, any number of floors (December 2026)

- **Typical floors.** A plan titled `TYPICAL FLOOR PLAN (1ST TO 9TH FLOOR)`, or
  odd and even floors, is built as every storey it stands for. The storeys share
  their meshes, so a 20-storey tower is a 3 MB model. Basements, stilts, podiums,
  mezzanines and penthouses stack in order; written levels set the heights.
- **One drawing per floor.** Several files make one building, in the wizard, the
  API and on the command line: `python main.py ground.dxf first.dxf second.dxf`.
- **Drawings in any style.** Layer names in 16 languages, or none that mean
  anything; walls as multilines, wide polylines, hatches or layers of lines;
  floors on separate layout tabs; damaged files and wrong encodings.
- **Room names from anywhere**: Indian and British usage (`MBR`, `SITOUT`, a
  `HALL` that is the living room) and the major drafting languages, so those rooms
  are furnished.
- **Curved walls, glass walls and shopfronts, courtyards** open to the sky, lift
  shafts and ducts kept apart from the rooms, balconies behind drawn railings.
- **Columns** standing clear of the walls, so a building on stilts stands on them.
- **A finished shell**: roof with upstand, slab edges, plinth, sills, skirting,
  casings, thresholds, guards on balconies and stairs, and the ground.
- **Tall buildings in the app**: one floor at a time, "Only this", "Up to this"
  and "Stand on this floor"; an edit to a repeated floor reaches its copies.

Known limits: curved walls are up to 13 mm out where their chords
meet; a drawing in single lines with everything on layer 0 is guessed at, and
says so (`WALLS_GUESSED`).

### Whole buildings: moving doors, stacked floors, stairs (December 2026)

- **Doors and windows open.** Each leaf is its own part, hinged where the
  drawing shows it. Click one, or use *Doors and windows* (`D`). Where the
  drawing does not show a side, the panel says it was assumed.
- **Floors named only in the title block are stacked**, and the review has a
  **Floors** panel to confirm, reorder or separate them (`--storeys` on the
  command line).
- **Stairs** between storeys, straight or with a half landing, that can be
  walked. A riser written beside a stair now gives the storey its height.
- `tools/verify_build.py` measures an exported model against the drawing.

## Fixed

### Buildings that came out wrong or were refused (December 2026)

- **The wall round the plot** closed the yard into a room with a roof, or got the
  drawing refused. It is left out and reported.
- **An elevation or section on the wall layer** beside the plan no longer refuses it.
- **A sheet border on layer 0** no longer joins two floors into one.
- **Glass drawn round a corner in one line** lost the room behind it.
- **Arcs drawn clockwise in a polyline** ran backwards.
- `GARDEN` was a living room, because it contains `DEN`.

### Accuracy of the model (December 2026)

- Openings drawn as two frame marks were built narrower than drawn, by the
  thickness of the frame.
- A storey's ceiling was laid on top of the floor above, raising every upper
  floor by 60 mm and burying the foot of its doors.
- A storey whose height the drawing states kept an assumed ceiling and lamp
  height.
- Assumed floor heights are recorded as assumed in the model file.

### Nothing goes to Gemini without being asked (December 2026)

- **A Gemini key in the environment was treated as consent on the command
  line.** A plain run sent the sample photographs; `--skip-vision` instead sent
  the drawing's geometry, with its file path on this computer. Now
  `--use-ai` is needed to send the photographs named with `--images`, and
  `--ai-styling` to send coordinates. Neither is ever on by itself.
- `--offline`, or `ARCHX3D_OFFLINE=1`, refuses both, and the two modules that
  can contact Gemini check it themselves.
- The styling request holds coordinates, sizes and types only. Text comments
  inside photographs are removed before upload; location data already was.
- The notice shown before photographs are analysed names the figures from the
  plan that go with them. It used to mention only the photographs.
- **Scripts that relied on `--images` alone must add `--use-ai`.** The wizard
  and the API behave as before.

### Keeping work, and finding the way back (client-ready work, December 2026)

- **Edits, reviews and finished models survive failure.** Unapplied edits stay
  in the browser through a failed Apply or a reload; analysing again asks
  first, keeps the previous edited review and can restore it; a failed or
  stopped build leaves the last good model in place.
- The wizard can be re-entered at any step, including the result; a damaged
  project says so instead of breaking the list; one lost poll no longer ends
  progress; hidden projects can be shown again.
- The review editor is readable in both themes, shows pending additions and
  lights at once, and lets storey height and drawing units be set.
- The desktop app opens on the dashboard and accepts files dropped on it.

### Furnishing around the real building (December 2026)

- **Without photographs, doors and windows never reached the furnishing step**,
  so wardrobes crossed windows and desks stood in doorways. Over 29 sample
  plans no door is now blocked, on either side; walls standing inside an open
  plan are avoided too.
- **Pictures, mirrors and televisions stood on the floor** (102 of them over
  the same plans). They hang on a wall, at a sensible height.
- **Bathrooms had no fittings.** They get a toilet, basin and shower, and a
  bath where there is room: 15 of 16 sample bathrooms have a toilet; the
  sixteenth has no pose for one clear of its door and window.
- Furniture is coloured by kind instead of uniformly grey, appliances and
  bathroom fittings have their own shapes, and wood grain runs along the plank.
- **Walking was slow, and the app used the wrong graphics chip.** One window
  pane made the viewer draw the scene twice a frame. Glass and special finishes
  are now drawn plainly, eight lamps are lit at a time, and the desktop app asks
  for the faster chip: 18 → 45 fps on integrated graphics, about 200 on a
  GTX 1650. The downloaded GLB keeps its full finishes.
- The viewer names the room you are in by storey and outline, lists rooms by
  level, and jumps to where a room can best be seen.
- **The desktop app sometimes would not start** ("ArchX3D could not start").
  A VPN or virtual networking can reserve a long run of the ports Windows gives
  out in order, and every local connection fails while the counter is inside
  it; here that was one launch in eight. The app steps over such a run when it
  starts and while it is open (`modules/local_ports.py`), restarts a backend
  that stops early, and shows the backend's own error if it cannot.
- Links that open a new tab did nothing in the desktop app; they open in the
  browser.
- Viewer: lamps no longer wash rooms out, the whole building is in view when
  it opens, and highlighting a room no longer fades shared materials elsewhere.

### Reconstruction engine

- **Doors and windows were missed where no wall line hosts them**: openings that
  fill the whole gap between two walls, wide leaves, doors on slightly shifted
  walls, and paired frames in cavity walls. **Measured effect** on the corpus:
  door recall 0.900 → 0.943 and precision 0.989 → 0.997; window recall
  0.880 → 0.923 and precision 0.997 → 1.000; room recall 0.948 → 0.954. One
  drawing scores worse (`resplan_res_11216_A`, see `tests/corpus/README.md`).
- **A room with one break in its walls was lost, and its floor with it.** Rooms
  were only the closed faces of the wall graph, and the floor slab is the
  union of the rooms. A doorway at the end of a wall drawn with no symbol, a
  folding door on another layer, a hall open to its stair — and the space
  was not a room: no floor, no ceiling, no furniture, absent from the room
  list. On a real two-storey drawing this was the 81 m² main hall of the
  ground floor; on the corpus it was mostly living rooms. Space the wall mass
  bounds is now recovered when walls run along at least 87 % of its boundary
  and the break is at most 3 m — a threshold measured on the corpus truth
  (53 of 56 candidates at or above it were real, missed rooms; below 0.80
  nearly all were notches outside a building). Space between two buildings is
  excluded. Recovered rooms carry `enclosure` and `open_length`, and
  validation reports each one closed across a real break.
  **Measured effect:** room recall 0.869 → 0.948, room-count accuracy
  0.840 → 0.879, footprint IoU median 0.9925 → 0.9948 (composed sites
  0.850 → 0.984); doors, windows, walls and building counts unchanged; median
  room-area error 0.075 → 0.078.
- **A house split by such a break could be read as two wall groups.** Groups
  that turn out to bound the same room are now joined
  (`structure.join_bridged`).

### Viewer

- **Walking out of any exterior door dropped the camera into a void** and
  teleported it back to the spawn: the model is a building with no ground
  around it. The walk collider now includes ground at the level of the lowest
  floor, so outside is somewhere to stand.
- **Outside was black** through every window and doorway in walk mode. Walk
  mode now draws a sky and ground derived from the chosen lighting (dark at
  night, warm at a low sun). Orbit keeps its dark drafting surface.
- **Walls showed moiré bands** where the sun grazed them: the shadow bias was
  a fixed 2 cm whatever the shadow map's resolution on the model. It is now a
  few shadow texels.
- **Keyboard shortcuts stopped working after clicking any toolbar button**
  (the focused button was treated like a text field). A button now only keeps
  Enter and Space.
- The viewer's back link opened a blank wizard; it now returns to the project.
- The room list no longer appends "· unknown" to every room.

### Furnishing

- **Both bedside tables stood in the same place, in every bedroom** — each
  chose the side of the bed nearer its own starting position — and halfway
  down the mattress. They now take opposite sides at the head of the bed, and
  one with no room on its side (a bed in a corner) is left out rather than
  placed elsewhere.

### Projects and jobs (API)

- Editing a review while its project is being analysed or built is refused
  with a reason (409). The edit used to be accepted and then overwritten, or
  left out of the model.
- Analysing an edited project again asks first, keeps the edited review, and
  can bring it back (`POST /api/projects/{id}/review/restore`).
- The scene graph, review and lighting choice are saved whole or not at all.
- A walkthrough video that fails or runs out of time no longer discards the
  finished model. It is rendered by a second Blender once the model is out,
  and the result says why there is no video.
- Every time limit is in `modules/limits.py`, and a build's limit is computed
  from its steps'.

- **A web page on another site could drive the local API.** The API has no
  login and trusted anything that reached `127.0.0.1` — which includes every
  page open in the user's browser. An upload form posted across origins needs
  no CORS preflight, so any site could start Blender builds or fill the disk.
  State-changing requests carrying a foreign `Origin` are now refused (403),
  and the server only answers to loopback `Host` names (DNS rebinding).
  Overrides: `ARCHX3D_ALLOWED_ORIGINS`, `ARCHX3D_ALLOWED_HOSTS`.
- **Two jobs could run on one project at once**, writing the same files from
  two threads (a double-clicked Generate, a second tab). A project now runs
  one job at a time; a second request is a `409`.
- **A failed or cancelled rebuild could damage a working project.** Builds
  staged every project through the server's one shared `data/` and `output/`
  and copied results out file by file. Each build now runs in a private
  directory inside its project (`<project>/.work/<job>`) and its results are
  promoted only when the whole build succeeded. A failed, cancelled or
  timed-out rebuild leaves the previous model exactly as it was. Analysis
  works the same way, so a failed re-analysis no longer leaves new walls
  beside old furniture.
- **A stale walkthrough video survived a rebuild** that did not render one,
  and was offered as the new build's video. It is now removed.
- **A job could not be cancelled, and a timeout orphaned Blender.**
  `POST /api/jobs/{id}/cancel` stops the job and its whole process tree
  (`main.py` and the Blender it started). Timeouts kill the tree too.
- **A crash while saving lost the project.** The manifest was truncated and
  rewritten in place; it is now written beside itself and moved into place.
  Concurrent manifest updates (an upload finishing during an analysis) are
  serialised per project instead of the last writer undoing the other.
- **An unknown job id was answered with someone else's model.**
  `GET /api/jobs/{id}/model.glb` fell back to whatever the last one-shot build
  left in `output/`. It now traces the job to its project (including across a
  restart, through the manifest) or returns 404.
- **Upload limits bounded what was kept, not what was read.** Uploads are read
  in chunks up to the limit; an over-limit request is refused from its
  `Content-Length` (413).
- **Unicode file names were mangled** (combining marks stripped), and names
  were sanitised with a routine that left reserved Windows names (`CON.dxf`).
- **A failed build's message was a raw log tail.** The reason is now extracted
  from the pipeline's error lines; the full log is kept as
  `output/build.log` and served from `/api/projects/{id}/files/build.log`.
- Generated files are served `Cache-Control: no-store`: every build of a
  project has the same URL, and a cached copy was the previous model.
- The job registry no longer grows without bound (finished jobs are pruned).

### Desktop

- **`build.ps1` announced the previous release's installer as its result**
  (it took the first `.exe` by name from a folder that keeps old ones). It
  now reports the newest.
- **Every pipeline stage flashed a console window** in the installed app: the
  backend runs without a console, and Windows gives console children of such a
  process a visible terminal of their own. All child processes (pipeline
  stages, Blender, ffmpeg, the DWG converter) are now started windowless.
  *Root cause identified from the code; to be confirmed in the rebuilt app.*

### Rendering

- **The walkthrough video was washed out** — pale grey on pale grey. Two
  causes: the render inherited Blender's default view transform (AgX with no
  look, a deliberately flat grading base), and the sky fill was applied to
  Blender's world at the strength meant for the viewer's one-sided hemisphere
  light, where it delivered as much light as the sun. The render now sets its
  colour management explicitly (`render.view_transform`, default `Standard`)
  and converts the sky setting for Blender (`WORLD_PER_SKY`). The lighting
  presets, the GLB manifest and the web viewer are unchanged.

### Web app

- **A failed analysis showed nothing at all** — its progress card was only
  drawn while running. It now stays, with the reason and "Try again".
- **A failed build was a dead end** — a red card with no button. It now offers
  Try again, Back to review, and the build log.
- **An unfinished project could be listed but never reopened**; the wizard
  only ever started blank. `/new?project_id=…` resumes a project at the step
  it was left at, or at its running job. Project cards, the command menu and
  the viewer's back link all lead there.
- **"Remove" only hid a project in one browser**; its files could never be
  deleted from the app. "Delete project…" now deletes the folder (with
  confirmation); "Hide from list" remains as the non-destructive option.
- **A project's name lived in one browser's storage.** It is now stored in
  the project's manifest.
- The images step said a build without photographs is "an unfurnished shell";
  it has been furnished deterministically for some time. Copy corrected.

## Added

- [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) — installing, the workflow, the
  viewer, files, troubleshooting, limitations.
  [`docs/RELEASING.md`](docs/RELEASING.md) — how a release is built and what
  is verified, including the installer steps that need administrator approval.
- `DELETE /api/projects/{id}`, `PATCH /api/projects/{id}` (rename),
  `POST /api/jobs/{id}/cancel`, `GET /api/projects/{id}/files/{name}`
  (`model.glb`, `scene.blend`, `walkthrough.mp4`, `build.log`).
- `GET /api/projects/{id}` now also reports `location` (the project's folder),
  `files`, `has_model` and `active_job`; the list reports `active_job`.
- The manifest records `name`, `last_job` (how the most recent job ended —
  survives a restart) and `generated_at`.
- `/api/health` and `/api/capabilities` report the version; capabilities also
  report where projects are stored, upload limits, and how to fix a missing
  Blender.
- **Explicit AI consent.** Photographs are sent to Gemini only when images are
  attached, the user has not switched AI off for the run (`use_ai`), *and* a
  key is configured. Otherwise rooms are furnished from the drawing and the
  job log says which condition decided it. The images step states, before the
  user commits, whether anything will be uploaded.
- Cancel buttons, staged progress (what is done / running / left) and the
  save location of the finished model in the wizard.
- "Walkthrough video" option on the review step (the wizard could not request
  one before); the result step plays it.
- The live build monitor (`/generate?job_id=…`) is now reachable — a project
  that is building links to it — and can cancel, and leads back to the project.
- Generation fails fast with installation instructions when Blender is
  missing, instead of after staging.
- `modules/version.py` as the Python side's version; `tests/test_version.py`
  keeps it equal to the installer, the Rust crate and the web package.

## Changed

- Dependencies: Next 15.5.21 → 15.5.29 and patch updates to `sharp`,
  `nanoid`, `source-map-js` (`npm audit fix`; 5 advisories → 1, a build-time
  one inside Next that needs a major upgrade).
- `desktop/verify-install.ps1` (new): the installer lifecycle check that needs
  administrator rights, scripted for the owner to run.
- `config.json`: `render.view_transform`, `render.look`, `render.exposure`.
- Wizard step 3 is labelled "Review" instead of "AI analysis" (no AI is
  involved unless the user opts in).
- `ARCHX3D_ALLOWED_HOSTS=testserver` is set by `tests/conftest.py` so the
  shipped server does not trust Starlette's test host name.

## Tests added

- `tests/test_api_integrity.py` (37): origin/host guard, upload limits, safe
  file names, atomic and concurrent manifest writes, one job per project,
  job pruning, private build directories, failed/cancelled rebuilds, real
  process-tree kills, persistence across a simulated restart, rename, delete.
- `tests/test_version.py` (3).
- `tests/test_recon_rooms.py` (+9): recovered rooms, the floor that follows
  them, the limits (too wide a break, an alcove, the gap between buildings),
  validation reporting, round trip.
- `tests/test_furnish_layout.py` (7): no overlapping furniture, furniture
  inside its room, bedside tables at the head on opposite sides — audited on
  two real drawings.
- `tests/test_api_integrity.py` (+7): the AI consent gate, every combination.
- `tests/test_corpus_metrics.py`: floors raised to the new measured figures.
- `web/tests/jobs.test.cjs` (14): job stages and progress, cancelled status,
  resume step, stored project names.
- `web/tests/walk.test.cjs` (+11): ground outside the building, and the
  colour of the sky from the lighting.
- Updated for the new child-process seam (`project_api._run_child`):
  three tests in `tests/test_pipeline_integrity.py`, one in
  `tests/test_input_hardening.py` (capabilities now include `blender.help`).
