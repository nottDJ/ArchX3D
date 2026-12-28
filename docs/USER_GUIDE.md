# ArchX3D — User guide

From a floor plan drawing to a 3D model you can walk through. This guide
covers installing, the first run, the workflow, the viewer, where your files
are, and what to do when something goes wrong.

Everything here runs on your own computer. No account is needed, and nothing
is uploaded anywhere unless you choose the optional AI step (see
[Using AI](#6-using-ai-optional)).

---

## Contents

1. [What you need](#1-what-you-need)
2. [Installing](#2-installing)
3. [First run](#3-first-run)
4. [From drawing to model](#4-from-drawing-to-model)
5. [The viewer](#5-the-viewer)
6. [Using AI (optional)](#6-using-ai-optional)
7. [Your projects and files](#7-your-projects-and-files)
8. [The command line](#8-the-command-line)
9. [Troubleshooting](#9-troubleshooting)
10. [Known limitations](#10-known-limitations)

---

## 1. What you need

| | |
|---|---|
| **Windows 10 or 11**, 64-bit | The desktop app is built for Windows. The command line and browser versions also run on macOS and Linux. |
| **Blender 4.2 or newer** | Free, from [blender.org](https://www.blender.org/download/). ArchX3D uses it to build the 3D model. It is not bundled; install it once. |
| A floor plan as **DXF** | Any DXF version. DWG works too if a converter is installed — see below. |
| ffmpeg *(optional)* | Only for the walkthrough video. Without it the video is still made, in a format some browsers will not play. |
| A Gemini API key *(optional)* | Only for furnishing from your own photographs. |

**DWG files.** DWG is a closed format. ArchX3D converts it to DXF on your
computer using either the free
[ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter)
or LibreDWG's `dwg2dxf`, if one is installed. Without one, a DWG upload is
refused with these instructions. The simplest route is usually **File → Save
As → DXF** in your CAD program.

## 2. Installing

**Desktop app.** Run `ArchX3D_<version>_x64-setup.exe` and approve the
Windows prompt (it installs for all users, so it needs administrator
permission). It appears in the Start menu as **ArchX3D**. Installing a newer
version over an older one keeps your projects; so does uninstalling.

The installer is not code-signed, so Windows SmartScreen may show "Windows
protected your PC" the first time: choose **More info → Run anyway**. There
is no automatic update; a new version is installed the same way.

**From source** (developers): see the [README](../README.md).

## 3. First run

When ArchX3D starts it looks for Blender in the standard install folders and
uses the newest one it finds.

- **"Blender not found"** — you can still upload, analyse and review a plan.
  Building the model needs Blender: install it and restart ArchX3D. If it is
  installed somewhere unusual, set the `ARCHX3D_BLENDER` environment variable
  to the full path of `blender.exe`.
- The first start after installing can take up to a minute while antivirus
  software scans the app's files.

## 4. From drawing to model

Choose **New** and follow the five steps.

**1 · Floor plan.** Drop in your DXF. ArchX3D reads the walls, doors, windows
and room names from the drawing itself and works out its units.

**2 · Reference images** — *optional, and usually skipped*. Choose **Continue
without images** and every room is furnished from its drawn type (bedroom,
kitchen, …) on your computer, with no AI.

**3 · Review.** A plan of what was found: rooms, furniture, lights. Move,
rotate, resize, retype or remove anything; add what is missing. The summary
at the top says whether any AI or network was used. Notes from the
reconstruction appear here too — for example, a room that was closed across a
gap in its walls, which is worth a look if a wall is missing from your
drawing.

**4 · Generate.** Pick the lighting (it can be changed later in the viewer),
tick **Walkthrough video** if you want an MP4 as well (this adds a few
minutes), and choose **Generate 3D model**. Progress shows the stage it is
in; **Cancel** stops it and leaves the project as it was.

**5 · Result.** **Explore in 3D** opens the viewer. You can also download the
model (`.glb`, opens in any 3D viewer and most engines), the Blender scene
(`.blend`) and the video. The page shows the folder where they were saved.

You can leave at any point. The project is saved as you go: open
**Projects**, find it, and it reopens at the step where you left it — or at
its progress, if it is still building. **Edit and rebuild** takes a finished
project back to the review.

### One drawing per floor

A building can be one DXF with every floor on it, or one file per floor. Drop
all the files at once, or add more under **Change floors** later. Each file is
read on its own, so they may be in different units and start at different
places. ArchX3D lists them top floor first and says how it knows each floor:

1. the title in the drawing (`FIRST FLOOR PLAN`), else
2. the file name (`GF.dxf`, `02_first_floor.dxf`, `Level 3.dxf`), else
3. the order of the files, bottom floor first. This is a guess and is marked.

Correct it with the floor menu or **Up** and **Down**. For a plan that is the
same on several floors, choose the first floor and then **Same up to**. A
drawing that is an elevation, a section or a second copy of another file is
listed under **Not used**. Two different drawings of one floor, or a file with
no plan in it, must be settled before you can go on.

### Tall buildings

The review shows one floor at a time; choose it above the plan, or step with
**Floor above** and **Floor below**. A plan that is used for several floors
appears once, as "Floors 1–9 (same plan)". What you change there is changed on
all of them; one of those floors cannot be furnished differently.

### If the drawing is refused

ArchX3D would rather refuse a drawing than build something wrong. The message
says what is wrong and what to do — most often: the layer with the walls is
switched off, the walls do not enclose any space, or it is not a floor plan. See
[Troubleshooting](#9-troubleshooting).

## 5. The viewer

Two ways to look at a model, switched from the toolbar or the keyboard.

**Walk** — first person, at eye height, with solid walls.

| | |
|---|---|
| Click the view | Take the mouse to look around. **Esc** releases it. |
| **W A S D** | Move |
| **Shift** | Run |
| Mouse | Look |
| **E** or click | Open or close the door or window you are looking at, within about 2 m |

A closed door is solid, so open it to go through. An open door never blocks
you, and one you close while standing in the doorway waits until you step away.

You start inside the largest ground-floor room. You can walk out of the
building: there is ground outside.

**Orbit** — the building as a model.

| | |
|---|---|
| Drag | Rotate |
| Scroll | Zoom |
| Right-drag | Pan |
| Click a door or window | Open or close it |
| **H** | Fit the building in view |

**Floors.** In a building of more than one storey the room list (**M**) also
chooses floors: look at **Only this** floor with its ceiling off, cut the
building open **Up to this** floor, or **Stand on this floor**. While you walk,
every floor is drawn.

**Everywhere**

| Key | |
|---|---|
| **O** / **W** | Orbit / Walk |
| **R** | Show or hide the roof and ceilings |
| **V** | Cycle view modes (full, interior, furniture only, …) |
| **M** | Room list — click a room to go there |
| **D** | Doors and windows list — open or close each one, or all of them at once |
| **L** | Lighting: presets (daylight, golden hour, night, …), sun, sky, lamps, exposure |
| **S** | Settings: walking speed, eye height, shadows, minimap |
| **P** | Save a screenshot |
| **Enter** | Full screen |

In walk mode, **W**, **S** and **D** move you while the view has the mouse;
press **Esc** first to use them as shortcuts.

Doors and windows open in models generated from this version on. In an older
model they stay as they were and the **D** list is unavailable: generate the
model again to have them move. Where the drawing does not show which way one
opens, ArchX3D chooses, and the list says "opening side assumed".

"As built" in the lighting panel is the lighting the model was generated
with. Changing lighting in the viewer does not change the saved model.

## 6. Using AI (optional)

If you add photographs of the interior in step 2 **and** have saved a Gemini
API key in **Settings**, ArchX3D can read furniture, materials and lighting
from them.

- The step says, before you continue, whether anything will be uploaded.
- The photographs are sent to Google's Gemini API, using your key, with a few
  figures from the plan: its overall dimensions and floor area, the ceiling
  height, the room count and the wall count. The drawing itself is never
  uploaded, and walls never come from a photograph.
- Untick **Use AI to analyse these photographs** to keep everything local for
  that run.
- With no key saved, nothing can be sent: the rooms are furnished from the
  drawing instead, and the progress log says so.

The key is stored on your computer and is never shown again after saving.

## 7. Your projects and files

Projects live in a folder on your computer, not in the app:

| | |
|---|---|
| Desktop app | `%LOCALAPPDATA%\ArchX3D\projects\<project id>\` |
| From source | `projects\<project id>\` in the checkout |

Inside each: your drawing and photographs, `data\` (what was reconstructed and
what you reviewed), and `output\` — `model.glb`, `scene.blend`,
`walkthrough.mp4`, `build.log` (the full log of the last build) and
`diagnostics\` (drawings of what each reconstruction stage found).

On a project's card: **Rename** (the name is stored with the project),
**Hide from list** (keeps the files), and **Delete project…** (removes the
folder for good, after asking).

## 8. The command line

```
python main.py plan.dxf --offline --furnish
```

or, with one drawing per floor,

```
python main.py ground.dxf first.dxf roof.dxf --offline --furnish
```

builds `output/model.glb` and `output/scene.blend` (and a video, unless
`--skip-render`) with no AI and no network. No command sends anything unless it
says `--use-ai` (with `--images`) or `--ai-styling`, even if a Gemini key is
set; `--offline` refuses both. Useful options:
`--lighting night`, `--wall-height 2.7`, `--scale 0.001` (metres per drawing
unit, only if the units were read wrongly), `--blender <path>`.
`python main.py --help` lists the rest. Floors are found as in
[One drawing per floor](#one-drawing-per-floor); with `--floors-in-order` the
files are taken bottom floor first whatever they say. A set with a floor in
doubt is refused, naming the file.

## 9. Troubleshooting

**"Blender was not found"** — install Blender 4.2+ from blender.org and
restart; or set `ARCHX3D_BLENDER` to the path of `blender.exe`.

**"The 3D build failed"** — the message gives the reason; the complete log is
`output\build.log` in the project folder (there is a link beside the error).
Choose **Back to review** to try again. The previous model, if there was one,
is untouched.

**The drawing could not be reconstructed** — open
`output\diagnostics\reconstruction.svg` in the project folder to see what was
found. Common causes:

- *Not a floor plan*, or a sheet of details and elevations. Export the plan
  alone.
- *Walls drawn in a way that is not recognised.* Walls should be on layers
  named for walls (`WALL`, `A-WALL`, `MUR`, …) or drawn as pairs of parallel
  lines. Double-line walls that cross without being trimmed at the crossing
  are not supported.
- *The file is a DWG renamed to .dxf.* Save it as DXF from your CAD program.

**The model is the wrong size** — the units were read wrongly. Re-run from the
command line with `--scale` (for a drawing in millimetres, `--scale 0.001`).

**A room has no floor, or is missing from the room list** — its walls have a
gap wider than 3 m, so it was not recognised as a room. Close the gap in the
drawing. The review step lists rooms that were closed across smaller gaps.

**The walkthrough video will not play** — install ffmpeg and rebuild; without
it the video is written in a format browsers do not support.

**The app says it cannot reach the server** — the background service has
stopped. Restart ArchX3D. From source, check that
`python -m uvicorn server:app --port 8000` is running.

**A project is missing from the list** — it may be hidden: hiding is per
browser. Its folder is still in the projects folder above, and creating or
re-opening it brings it back.

**Slow or choppy viewer** — turn off **Shadows** in Settings (**S**). Very
large models switch to reduced quality automatically and say so.

## 10. Known limitations

- **DXF in, one building per project**, as one drawing or up to 60. DWG needs a converter on your
  computer. Scanned or PDF plans are not supported.
- **Storey heights are estimated** (3 m per storey) unless the drawing states
  levels, or writes the riser beside a stair (`Riser - 0.125m`). The review
  says when a height was assumed; change it with the storey height setting.
- **How floors stack** is read from the drawing's titles. Where it does not say,
  the review asks: put the plans in order under **Floors**. Changing the order
  reads the drawing again.
- **Roofs are flat slabs.**
- **Stairs** are built when straight or turning once on a half landing, and only
  to a floor above. Others are left out. Which flight is climbed first is
  assumed unless one is marked `UP`.
- **Furniture is schematic** — simple shapes of the right size in sensible
  places, not a library of detailed models. Rooms without a name on the
  drawing are typed by their size and contents, which can be wrong; retype
  them in the review.
- **A gap wider than 3 m** in a room's walls leaves it unrecognised.
- **Double-line walls that cross untrimmed** are refused.
- The desktop app is **Windows only**.
