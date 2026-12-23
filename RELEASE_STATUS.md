# ArchX3D — release status

**Target version:** 2.1.0  **Last updated:** 2026-12-24

**Classification: RELEASE CANDIDATE.**
The whole journey passes in the packaged app on the development machine. It is
**not RELEASE READY** until a person has run the installer: installing needs
administrator approval, and no clean Windows machine was available. See "Needs
the owner".

Labels: NOT READY · DEMO READY · RELEASE CANDIDATE · RELEASE READY.
Everything below was measured on 2026-12-24 unless it says otherwise.

Work is committed locally on `develop/2.1-client-ready`, on top of the
checkpoint `dcc978c` (`checkpoint/2.1.0`). Nothing has been pushed.
`CHANGELOG_UNRELEASED.md` says what changed; `docs/PROGRESS.md` how it went.

## The artefact

| | |
|---|---|
| Installer | `desktop\src-tauri\target\release\bundle\nsis\ArchX3D_2.1.0_x64-setup.exe` |
| Size | 108,659,152 bytes |
| SHA-256 | `8425a06694fdad2e3fed802e25f7c9cacb0a83ce9e206baded7507f967991373` |
| Built | 2026-12-24, by `desktop\build.ps1`, from commit `ff610c2` |
| Signed | No — SmartScreen will warn on first run |

An installer dated 16 November or earlier predates this work. Do not ship it.

## Test results

| Check | Result |
|---|---|
| Python suite (without real Blender) | 1,859 passed, 5 skipped |
| Real-Blender integration | 9 passed (Blender 5.3) |
| Web tests, type check | 232 passed, clean |
| Reconstruction corpus | 79 drawings, table below |
| Furniture layout, 29 sample plans | 0 blocked doors, 0 pieces in walls, 0 wall items on the floor |
| Packaged app, driven through its own window | 16 of 16 checks, with a small and a two-storey drawing |
| Packaged app, repeated launches | 5 of 5, each started inside a block of reserved ports; a project reopened 16 of 16 times while forced into the block 134 times in a minute |

**The packaged app** was run in place with its data and browser profile
redirected: dashboard → new project → DXF → review → an edit → real Blender
build → result → GLB download → viewer → reopen → close (nothing left running)
→ relaunch with the project still listed.

### Reconstruction accuracy against ground truth

| Metric | Checkpoint | Now |
|---|---|---|
| Door precision / recall | 0.989 / 0.900 | **0.997 / 0.943** |
| Window precision / recall | 0.997 / 0.880 | **1.000 / 0.923** |
| Room recall | 0.948 | 0.954 |
| Footprint IoU, median | 0.9948 | 0.9955 |
| Building and storey count correct | 0.959 | 1.000 |
| Unit detection | 1.000 | 1.000 |

One drawing scores worse and its truth file is probably wrong; see
`tests/corpus/README.md`.

### Viewer speed, walking, 1400 × 900

| Graphics | Before | Now |
|---|---|---|
| AMD integrated | 18–21 fps | 45 fps |
| NVIDIA GTX 1650 (now chosen by the app) | not used | about 200 fps |

### Build times (November, not re-measured)

| Plan | Walls / rooms | Reconstruct | Furnish | Blender + GLB | Total | GLB |
|---|---|---|---|---|---|---|
| Small (apartment) | 9 / 6 | ~1 s | ~1 s | ~5 s | 7.8 s | 0.3 MB |
| Medium (two-storey house) | 56 / 22 | ~2 s | ~5 s | ~5 s | 12.4 s | 0.9 MB |
| Large (clinic) | 602 / 260 | ~10 s | ~24 s | ~50 s | 84 s | 7.0 MB |

### Security (measured)

- Local API: foreign-origin writes refused, non-loopback `Host` refused,
  oversized bodies refused before being read, uploads read in bounded chunks,
  client file names sanitised, project ids validated on every route — 44
  tests, plus the frozen backend's live 403.
- `npm audit --omit=dev`: 5 advisories (1 critical, 4 high) → **1 high
  remaining**. Fixed by patch updates (Next 15.5.21 → 15.5.29, sharp, nanoid,
  source-map-js). Remaining: the PostCSS copy bundled inside Next, used only
  at build time on this project's own stylesheets; its fix is a major Next
  upgrade and was not taken. The shipped app is a static export with no Next
  server, so the server-side Next advisories did not apply at runtime either
  way.
- **Not run:** a Python dependency audit (`pip-audit` is not installed;
  `pip install pip-audit && pip-audit -r requirements.txt`).

---

## Needs the owner

1. **Run the installer check**, from an *elevated* PowerShell:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\desktop\verify-install.ps1
   ```

   It installs over the installed version, starts the app, uninstalls, checks
   your projects are still on disk, installs again and writes
   `desktop\verify-install-report.txt`. The script itself has never been run
   elevated. Then do steps 4, 5 and 10 of `docs/RELEASING.md` §5 by hand.
2. **Try it on a clean Windows PC** (or Windows Sandbox) with Blender installed.
3. **Drag a DXF from Explorer onto the app.** The setting that blocked it is
   fixed, but a real Explorer drag was not exercised.
4. **Try real client drawings**, and a DWG with a converter installed.
5. **Decide on the Gemini fix.** Command-line builds can send sample
   photographs or drawing data to Gemini when an API key is set. Use
   `--offline` for client drawings until it is fixed. The app asks first.

### Something my testing did that you should know about

The first desktop-shell runs redirected the app's *data* to a scratch folder
but not its WebView profile, which the release shell shares with your
installed ArchX3D. They left two test entries in the browser-side project
index, two saved camera poses for those models, and switched the viewer from
Walk to Orbit. I removed exactly those and restored Walk, and verified it with
a separate read: what remains is your own saved camera pose, the settings, and
an empty index. Your project folders (`%LOCALAPPDATA%\ArchX3D\projects`, last
modified 14 September) were never touched. Two things I cannot know: whether
the index key existed before (it is now present and empty, which behaves the
same), and whether you had changed the viewer's lighting sliders (those fields
are rewritten from each model while the preset is "As built"). Later runs
isolate the profile (`WEBVIEW2_USER_DATA_FOLDER`), and `docs/RELEASING.md`
now says to.

### Repo hygiene proposal (not applied)

| What | Size | Finding | Suggestion |
|---|---|---|---|
| `output/sequence/` (500 JPEGs) | 58.5 MB | Frames extracted from a downloaded video by `extract_frames.py`; not produced by the pipeline; referenced by nothing; already in `.gitignore` but tracked | `git rm --cached` — keep the files locally |
| `ezgif-8a8f61de2598a329-jpg/` (300 JPEGs) | 8.0 MB | Referenced by nothing | Same, or delete if not wanted |
| `model.glb` (root) | 14.0 MB | Referenced by nothing in code or tests | Same |
| `output/model.glb`, `scene.blend`, `walkthrough.mp4` | 0.4 MB | Results of a past run | Same |
| `uploads/20260617_102040_sba.dxf` | 5.8 MB | **Used by tests** (`test_recon_doors`, `test_recon_levels`) | Keep; ideally move to `tests/fixtures/real/` |
| `data/*.json` (9 files) | 1.2 MB | Past-run intermediates; two are named by test fixtures | Review individually |
| `walkthrough.py`, `extract_frames.py`, `verify_import.py` | — | One-off scripts with paths on another machine (`D:/program/…`); referenced by nothing | Delete or move to `tools/legacy/` |
| `create_dxf.py`, `create_complex_dxf.py`, `test_*.dxf` | — | Generate the sample plans `main.py` defaults to | Keep |

Untracking does not shrink history; that would need a history rewrite, which
is the owner's decision and was not considered here.

---

## Known bugs and limitations

- **Installing, upgrading and uninstalling are unverified** (above). The
  installer is unsigned; there is no auto-update.
- **Blender must be installed separately.** Without it, upload and review work
  and generation explains what is missing.
- Where a VPN or virtual networking reserves local ports, one request can fail
  in the second before the app steps over them. Failed requests can be
  repeated; unapplied edits are kept.
- The GLB carries flat colours, not image textures. Wood grain and weave are
  procedural and appear only in the Blender scene and video.
- The viewer draws glass as plain transparency, without refraction.
- Doors and windows are still missed in some drawings (about 6 % and 8 % on the
  corpus), mostly cavity-wall BIM exports and contradictory line work. The
  review step cannot add or correct doors and windows yet.
- Room types of unlabelled rooms are guesses and can be wrong.
- Storey heights are assumed (3 m) unless stated or set; roofs are flat; stairs
  are not modelled.
- A very small bathroom may have no room for its fittings clear of the door.
- DWG conversion has never run against a real ODA/LibreDWG converter.
- Mouse look under pointer lock was not machine-verified.
- Python dependency audit not run; one build-time npm advisory open.
