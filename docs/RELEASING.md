# ArchX3D — Releasing

How a release is built, and what has to be *seen working* before it is called
one. Passing tests are necessary and not sufficient: every release ships an
installer, and the installer is what is verified.

The current state against this list is kept in
[`RELEASE_STATUS.md`](../RELEASE_STATUS.md).

---

## 1. Version

One version, four files (their toolchains each read their own):

| File | Field |
|---|---|
| `modules/version.py` | `__version__` — what the API reports |
| `web/package.json` | `version` |
| `desktop/src-tauri/tauri.conf.json` | `version` — the installer's name and "Apps & features" entry |
| `desktop/src-tauri/Cargo.toml` | `[package] version` |

`tests/test_version.py` fails if they differ. The new version must be higher
than the last installer shipped, or Windows treats the install as a downgrade.

## 2. Gates that run without a person

```powershell
python -m pytest tests/ -q
cd web; npm run typecheck; npm test; npm run build; cd ..
cargo check --manifest-path desktop/src-tauri/Cargo.toml
$env:ARCHX3D_RENDER_INTEGRATION = "1"; python -m pytest tests/test_render_blender.py tests/test_doors_blender.py -q
python tools/corpus/evaluate.py      # rewrites docs/CORPUS_REPORT.md
```

A change to the reconstruction engine is accepted on the corpus numbers, not
on the tests alone: compare `docs/CORPUS_REPORT.md` before and after, and
raise the floors in `tests/test_corpus_metrics.py` when a metric improves.

## 3. Build

```powershell
.\desktop\build.ps1
```

Frontend → frozen backend → installer, about eight minutes cold. The
installer is written to
`desktop\src-tauri\target\release\bundle\nsis\ArchX3D_<version>_x64-setup.exe`.
Prerequisites are in [`DESKTOP.md`](DESKTOP.md).

## 4. Verify the build before installing it

These need no administrator rights and catch most packaging faults.

**The frozen backend, on its own.** Start it against an empty data folder and
run the workflow over HTTP:

```powershell
$env:ARCHX3D_DATA_ROOT = "$env:TEMP\archx3d-verify"; $env:ARCHX3D_PORT = "8791"
.\desktop\dist\archx3d-backend\archx3d-backend.exe
# in another shell:
curl http://127.0.0.1:8791/api/health          # reports the new version
curl http://127.0.0.1:8791/api/capabilities    # Blender found; where projects go
```

then create a project, analyse and generate (the wizard, or the calls in the
README). A frozen build that cannot find a module fails here, at the stage
that imports it.

**The release shell.** `desktop\src-tauri\target\release\archx3d-desktop.exe`
runs in place, with the backend beside it. Open it, build a model from a DXF,
open the viewer.

Run it in place with **both** of its stores redirected, or it shares them
with an installed copy:

```powershell
$env:LOCALAPPDATA = "$env:TEMP\archx3d-shell"                      # projects
$env:WEBVIEW2_USER_DATA_FOLDER = "$env:TEMP\archx3d-shell\webview" # browser-side storage
.\desktop\src-tauri\target\release\archx3d-desktop.exe
```

`LOCALAPPDATA` alone moves the projects but not the WebView profile, which is
found through the Windows known-folder API, not the variable. A test run
without the second line writes its project index entries and viewer settings
into the installed app's storage. Adding
`WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9222` lets the
window be driven over the DevTools protocol.

## 5. Verify the installer (needs administrator approval)

The installer is per-machine, so each of these raises a Windows prompt.
Steps 1–3 and 6–9 are scripted — from an **elevated** PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\desktop\verify-install.ps1
```

It installs silently over whatever is there, starts the installed app, asks
its backend for its version, Blender and project list, closes it and checks
nothing is left running, uninstalls, checks the projects are still on disk,
installs again, and writes `desktop\verify-install-report.txt`. Steps 4, 5 and
10 are for a person: build a model and walk through it in the installed app.
Each run replaces the installed copy and overwrites the report, so check the
SHA-256 at the top of a report against the build it is said to cover.

On a machine that has the previous version installed:

| # | Step | Expect |
|---|---|---|
| 1 | Run the new installer over the installed version | Completes; "Apps & features" shows the new version |
| 2 | Start ArchX3D from the Start menu | Window opens within a minute; no console windows appear |
| 3 | Projects | Projects made with the previous version are listed and open |
| 4 | New → a DXF → Continue without images → Generate | Model is built; no console windows flash during the build |
| 5 | Explore in 3D | Walk: inside the building, WASD moves, walls are solid, you can walk outside. Orbit: rotate, zoom, pan |
| 6 | Close and reopen the app | The project is listed and opens at its result |
| 7 | Task Manager after closing | No `archx3d-backend.exe` or `blender.exe` left running |
| 8 | Uninstall from "Apps & features" | Removed from the Start menu; `%LOCALAPPDATA%\ArchX3D\projects` still there |
| 9 | Install again | Projects from before the uninstall are listed |
| 10 | Rename Blender's install folder, start the app | A clear "Blender not found" message; upload and review still work; Generate fails with the same instructions. Rename it back. |

On a machine that has never had ArchX3D: steps 1–7, starting from a fresh
install.

## 6. Release notes

`CHANGELOG_UNRELEASED.md` becomes the release's notes: move its contents under
a heading for the version and start the file again.

## 7. Publishing

Committing, tagging, pushing and creating a release are the owner's actions.
Nothing in this repository's tooling does them.
