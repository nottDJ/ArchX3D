# ArchX3D — Interactive architectural viewer (v1.0)

Explores a generated building in the browser: orbit it, walk through it, open
its doors and windows, take the roof off, isolate the structure, and fly to a room — without downloading
the GLB.

```
   GLB ──► classify every mesh ──► index by kind, room, collider
                                        │
        ┌───────────────────────────────┼───────────────────────────────┐
        ▼                               ▼                               ▼
   roof toggle                    view modes                     walk collision
   (fade in/out)              (visibility only)                (capsule vs BVH)
```

**Not a glTF viewer.** A generic viewer shows you a mesh. This one knows which
mesh is the roof, which room a sofa is in, and what the camera may walk through
— because the generator writes that down, and because it infers it when an
older model does not.

**Nothing in the reconstruction pipeline changed.** The DXF parser, vision
pipeline, scene graph, optimiser and Blender geometry are untouched. The one
addition on the Python side is [§7](#7-metadata-in-the-glb): a tagging pass that
labels objects before export and creates no geometry.

---

## Contents

1. [Where it lives](#1-where-it-lives)
2. [Architecture](#2-architecture)
3. [Controls](#3-controls)
4. [The camera system](#4-the-camera-system)
5. [Roof detection](#5-roof-detection)
6. [Collision](#6-collision)
7. [Metadata in the GLB](#7-metadata-in-the-glb)
8. [View modes](#8-view-modes)
9. [Rooms and the minimap](#9-rooms-and-the-minimap)
10. [Performance](#10-performance)
11. [Testing](#11-testing)
12. [Configuration and deployment](#12-configuration-and-deployment)
13. [Future extensions](#13-future-extensions)

---

## 1. Where it lives

```
web/
├── app/viewer/page.tsx              /viewer route — resolves the model URL
├── types/viewer.ts                  the shared vocabulary
├── lib/viewer/                      pure logic — no three.js, unit-tested
│   ├── classify.ts                  what is this mesh?
│   ├── bounds.ts                    framing, spawn points, plan ↔ viewer
│   ├── movement.ts                  walk feel: acceleration, gravity, stepping
│   ├── manifest.ts                  the room block from the GLB
│   ├── openings.ts                  doors and windows that move, and what they block
│   ├── openingBatches.ts            draws every leaf in a few calls
│   └── settings.ts                  defaults, validation, persistence, store
├── hooks/
│   ├── useGLTFModel.ts              load with progress, errors and disposal
│   ├── useRoofDetection.ts          index the model; roof detection
│   └── useViewerSettings.ts         React's view of the settings store
└── components/viewer/
    ├── ViewerClient.tsx             lazy, client-only entry point
    ├── Viewer.tsx                   DOM: overlays, shortcuts, fullscreen
    ├── Scene.tsx                    everything inside <Canvas>
    ├── Model.tsx                    the GLB in the scene
    ├── Lighting.tsx                 HDRI, tone mapping, shadows
    ├── CameraController.tsx         modes, framing, fly-to, persistence
    ├── OrbitController.tsx          orbit / pan / zoom
    ├── WalkController.tsx           WASD, pointer lock, gravity
    ├── CollisionManager.tsx         merged BVH, capsule solver
    ├── RoofManager.tsx              roof fade
    ├── OpeningManager.tsx           clicks, keys and motion for doors and windows
    ├── OpeningsPanel.tsx            the list of them, as switches
    ├── VisibilityManager.tsx        view modes, wireframe, room highlight
    ├── Toolbar.tsx  SettingsPanel.tsx  RoomNavigator.tsx
    └── Minimap.tsx  LoadingOverlay.tsx  icons.tsx
```

> **A note on the path.** The brief specified `frontend/src/components/viewer/`.
> This repository's frontend is `web/`, with no `src/`, and the instruction to
> integrate rather than replace the existing frontend architecture takes
> precedence over the literal path. Everything else — file names, structure,
> responsibilities — follows the brief exactly.

### The pure / impure split

`lib/viewer/*` imports no `three`. It takes plain numbers and records, and
returns plain numbers and records. This is the same split the Python side
already uses, where `blender/colour.py` decides and `blender/materials.py`
builds — and it is why 117 tests run in 176 ms with no GPU, no canvas and no
model.

The rule: **if it is a judgement, it goes in `lib/`. If it needs a renderer, it
contains no judgements.**

---

## 2. Architecture

```mermaid
flowchart TB
  subgraph DOM
    V[Viewer.tsx] --> TB[Toolbar]
    V --> LO[LoadingOverlay]
    V --> SP[SettingsPanel]
    V --> RN[RoomNavigator]
    V --> MM[Minimap]
  end

  V -->|useGLTFModel| GLB[(model.glb)]
  V --> C{{Canvas}}

  subgraph Scene["Scene.tsx — three.js"]
    C --> M[Model]
    C --> L[Lighting]
    C --> VM[VisibilityManager]
    C --> RM[RoofManager]
    C --> CC[CameraController]
    CC --> OC[OrbitController]
    CC --> WC[WalkController]
    WC --> CM[CollisionManager]
  end

  M -->|useModelIndex| IDX[[index: byKind, byRoom, colliders, bounds]]
  IDX --> VM
  IDX --> RM
  IDX --> CM

  CC -.commandsRef.-> TB
```

### The two boundaries that matter

**DOM / scene.** Everything in `Viewer.tsx` is HTML; everything in `Scene.tsx`
is three.js. They communicate downward through plain-data props and upward
through `commandsRef` — an imperative handle populated inside the canvas by
`CameraController` and called by the toolbar. Writing a `<div>` inside a
`<Canvas>` produces a blank screen with no error, so the boundary is a file
boundary to make it visible.

**Index once, look up many.** `useModelIndex` walks the model once at load and
produces `byKind`, `byRoom`, `colliders`, `bounds` and statistics. Hiding the
roof, switching view modes, flying to a room and building the collider are then
array lookups rather than four more traversals of a 100,000-object scene.

### Re-render discipline

Walking around a building costs **zero React renders**. The frame loop reads
settings through `getSettings()` — a module-level store, not a hook — so
dragging the speed slider while walking changes your speed without re-rendering
the canvas tree. The only things that render during interaction are throttled
deliberately: FPS at 2 Hz, minimap pose at 15 Hz and only when the camera has
actually moved.

---

## 3. Controls

### Orbit mode

| Input | Action |
| --- | --- |
| Left drag | Rotate |
| Right drag / two-finger drag | Pan |
| Scroll / pinch | Zoom |
| Click a door or window | Open or close it |
| Click a room in the list or minimap | Fly to it |

### Walk mode

| Input | Action |
| --- | --- |
| Click the canvas | Capture the pointer |
| `W` `A` `S` `D` / arrows | Move |
| Mouse | Look |
| `Shift` | Run |
| `E` or click | Open or close the door or window you are looking at, within 2 m |
| `Q` / `E` | Down / up — free flight only, when collision is off. There, click opens doors |
| `Space` | Jump — disabled by default, see [§6](#6-collision) |
| `Esc` | Release the pointer |

Keys are matched on `KeyboardEvent.code`, so `KeyW` is the same physical key on
AZERTY — where `event.key` would report `"z"`.

### Shortcuts

| Key | Action |
| --- | --- |
| `O` | Orbit mode |
| `W` | Walk mode |
| `R` | Toggle roof |
| `V` | Cycle view mode |
| `F` | Toggle wireframe |
| `H` | Reset camera |
| `P` | Screenshot |
| `M` | Room list |
| `D` | Doors and windows list, with *Open all* and *Close all* |
| `S` | Settings |
| `Enter` | Fullscreen |

**While the pointer is locked, `W`, `S` and `D` move rather than switching mode or
opening a panel.** They are movement keys first; a viewer where walking backwards opens a settings
panel is not usable. Every other shortcut works in both modes.

---

## 4. The camera system

Two modes, one orchestrator. `CameraController` owns *where the camera is*;
neither controller knows the other exists.

### Mode transitions

Switching is not just swapping controllers. Orbit needs a position and a target;
walk needs a position, a yaw, a pitch, an eye height and a floor to stand on.
Each transition saves the pose it is leaving and restores — or derives — the one
it is entering, so orbit → walk → orbit returns you to where you were.

### Entering walk mode

1. Use the saved walk pose for this model, if there is one.
2. Otherwise spawn at the centre of the **largest room** — better than the plan
   centroid, which in an L-shaped building lands in the notch, outside the walls.
3. Raycast down through the collider and stand on whatever is below, so a saved
   eye height from a different model cannot leave you inside a slab.
4. Face the middle of the building, so the first thing you see is the interior
   rather than the wall you happen to be against.

**Step 3 probes from the feet, not from above the head.** The probe originally
started at `eyeY + 3`, meaning a spawn at 1.65 m cast its ray from 4.65 m — and
in a building with 3 m walls the first surface below that is the *ceiling*. The
camera was then placed an eye height above the roof, so walk mode began
standing on top of the building looking down at it. `floorProbeHeight` starts
the ray `FLOOR_PROBE_MARGIN` (0.3 m) above the feet: enough to clear being
slightly sunk into the slab, far too little to ever begin above a ceiling.

### Framing

`fitCameraToBox` backs off until **every corner** of the building is in frame,
perspective included. Fitting on
height alone crops a wide building at the sides — the common case, since
buildings are much wider than they are tall. The default direction is a raised
three-quarter view, which is how architectural drawings are conventionally
presented because it reads plan and elevation at once.

### Persistence

Camera poses are stored in `localStorage`, **keyed on the model URL**:

```
archx3d.viewer.camera.v1:http://localhost:8000/api/projects/abc/model.glb
```

Per model, not globally — resuming a position from a different building drops
you inside a wall or a hundred metres above a bungalow. Settings are separate
and global (`archx3d.viewer.settings.v1`), because a walking speed is a
preference and a camera position is not.

Everything read back is validated and clamped. `localStorage` is user-writable
and survives across versions; a `walkSpeed` of `null` from an older build must
not put the camera in orbit around Jupiter.

---

## 5. Roof detection

The single most-used control, and the reason it is a first-class feature.

Every generated building has a ceiling — a room without one renders with light
pouring in and looks nothing like its reference photograph. That same ceiling
makes the interior invisible from outside, so the default view of a finished
model is a box.

### Three sources, in order of trust

| Rung | Source | Reliability |
| --- | --- | --- |
| 1 | `extras.archx3d_kind === "roof"` | Exact. Any current build. |
| 2 | Mesh named `Ceiling` or `Roof` | Reliable for older builds. |
| 3 | A thin plate, high up, spanning the plan | Inference. |

Rungs 4 and 5 in `classify.ts` — ancestor inheritance and the geometric test —
round out the ladder for models from other tools.

### Whole-name matching

`ceiling_fan_fan_1` starts with "ceiling". A substring test would hide the fan
with the roof, and the user would be left wondering where it went. Shell names
are matched on the **whole** name, after stripping Blender's `.001`
de-duplication suffix. Both the Python and TypeScript sides have an explicit
test for this case.

### The geometric test, and why it is reluctant

```
thickness / building height  ≤ 0.12    a plate, not a wall
(base − floor) / height      ≥ 0.75    in the top quarter
footprint / plan footprint   ≥ 0.30    spans the building, unlike a shelf
```

Deliberately strict. It would rather miss a roof than hide a mezzanine floor: a
missed roof is visible and the user can switch to Interior view, while a wrongly
hidden floor is a piece of the building that has silently vanished. The
mezzanine case has its own test.

### Fade, not blink

The roof fades over 180 ms. A hard cut through a large surface reads as a glitch
— the eye cannot tell whether geometry was removed or the camera moved — while a
short fade reads unmistakably as *that thing was taken away*. Once fully
transparent the mesh is hidden outright, because a transparent surface is still
rasterised and a ceiling covers the whole viewport.

`RoofManager` is the **sole owner** of roof visibility. `VisibilityManager`
skips the roof entirely: two effects writing `visible` on the same objects race
on cleanup order, which shows up as a roof reappearing when an unrelated setting
changes.

---

## 6. Collision

### Why not raycasts

Casting a few rays and stopping on a hit fails three ways in a real building:
rays miss thin geometry at glancing angles, so you slip through a wall you
approached diagonally; a handful of rays cannot describe a body, so you clip
corners; and per-triangle testing against 400,000 triangles is O(n) per frame.

### What it does instead

```
collidable meshes ──► StaticGeometryGenerator (merge, positions only)
                  ──► MeshBVH
                          │
   camera capsule ────────┴──► shapecast ──► push out ──► slide
```

**One merged BVH.** Built once per model by `StaticGeometryGenerator`, which
bakes world transforms so the result needs no matrix at test time. Positions
only — normals and UVs are several times the data and collision never reads
them.

**A capsule, not a box.** A vertical segment with a radius:

```
 eye ──────●  ┐   segment.start = eye − radius
           │  │
           │  ├── eye height (1.65 m default)
           │  │
 feet ─────●  ┘   segment.end   = eye − height + radius
```

A capsule cannot catch on a corner — there is no edge to snag — so walking along
a wall slides instead of stuttering. Radius is 0.28 m: narrow enough to fit
through a 0.8 m doorway without brushing both jambs, wide enough that no
realistic wall can be crossed in one sub-step.

**Sliding.** After resolution, only the velocity component heading *into* the
surface is cancelled. Keeping the tangential part is what makes walking into a
wall at an angle slide along it rather than stop dead.

**Sub-stepping.** A capsule moved further than its own radius in one step can
pass clean through a wall. `subStepCount` splits any frame whose motion exceeds
0.2 m, capped at six steps. This matters after a stall — a tab switch can
produce a `dt` of half a second, and `clampDelta` caps that at 0.1 s so a stall
costs a moment of movement rather than your position.

### What collides

| Collides | Does not |
| --- | --- |
| walls, floors, slabs | furniture |
| roof, ceilings | decor |
| columns, beams, stairs | appliances |
| closed doors and windows | open ones, see [§6a](#6a-doors-and-windows) |
| unclassified meshes | |

Furniture is excluded on purpose: a walkthrough that snags on a rug or cannot
round a coffee table feels broken, and users consistently expect to walk
*through* the contents of a room and *around* its structure. Unclassified meshes
are included — an unknown mesh in a building is far more likely to be part of it
than not, and a false collider is a smaller failure than falling out of the
world.

Storeys that repeat a plan share their meshes in the file, and share one tree
here: `buildCollider` compares floors by their geometry objects and placements,
builds a tree for each distinct one and asks it at every height it stands at. A
floor with one more wall gets a tree of its own. `tests/tower.test.cjs` holds
the answers equal to those of a single merged tree.

**Collision is keyed on the model, not the view mode.** Hiding the roof must not
let you walk out through the ceiling, and a user in Furniture view still expects
walls to be solid.

### Gravity and jumping

Gravity is 9.81 m/s² with a terminal velocity, so a fall through a gap cannot
outrun the solver. Jumping is **off by default** — an architectural walkthrough
is not a platformer — and can be enabled in settings. Holding the key mid-air
does nothing.

Turning collision off enables free flight, with `Q`/`E` for vertical movement.

---

## 6a. Doors and windows

A leaf the generator exports as its own node opens and closes. Everything about
it is read from the node's `extras`, never its name, because the loader rewrites
names:

| Extra | Meaning |
| --- | --- |
| `archx3d_part` | `door_leaf` or `window_sash`: this node moves |
| `archx3d_opening` | The opening it belongs to. The leaves of a double door share it and move as one |
| `archx3d_building`, `archx3d_level` | Part of the identity: ids may repeat between storeys |
| `archx3d_motion` | `swing`, `slide` or `overhead` |
| `archx3d_open_angle` | Swing: signed degrees about local +Y |
| `archx3d_slide_m` | Slide: signed metres along local +X |
| `archx3d_lift_m` | Overhead: how far the foot of the leaf rises in all, which is its height |
| `archx3d_tilt_deg` | Overhead: signed degrees about local +X, the sign taking the top edge indoors |
| `archx3d_motion_source` | `assumed` when the drawing did not show how it opens; the list says so |

The node rests closed, its origin on the hinge line at the foot of the leaf,
local +X toward the free edge. The motion is composed with that rest transform
and every pose is computed from it, so a leaf in an angled wall opens from the
wall's angle and never drifts. An overhead door tips up and over: its foot rises
as it tilts, by `lift × (1 − cos tilt)`, so its top edge stays at head height
and it ends lying flat under it, clear of the floor above. Without a tilt it
goes straight up. A leaf with no usable motion stays shut. **An
older GLB has none of these and behaves exactly as before**; the toolbar button
is disabled and says why.

### What a leaf blocks

| State | Walker |
| --- | --- |
| Closed, or nearly | Solid, like the wall it is in |
| Open, or opening | Passes through everything, the leaf included |
| Closing on someone | Waits, still open, until they have stepped away |

An open leaf is not solid because one standing across a narrow corridor would
seal it, and a room must not become unreachable by how a door was left. A leaf
turns solid only when nobody is where it closes, so it can never push the walker
or shut them inside itself. If the walker is *put* inside a closed leaf — a
remembered position, a flight to a room — that leaf lets them out first.

A doorway narrower than the walker's 0.56 m body lets the walker through as if
turned sideways: a 0.6 m bathroom door in its frame leaves 0.5 m.

Leaves are not in the merged BVH. Each is one box, tested directly, so a toggle
changes a flag and rebuilds nothing.

### Pointing

In orbit, a click on a leaf; a press that wanders more than 5 px is a drag. On
foot, the middle of the view, marked with a dot. An open door also answers from
its empty doorway, since a sliding door inside its wall or a garage door
overhead has no leaf left to point at. Anything solid in between blocks it; in
orbit, glass does not.

With reduced motion requested by the system, leaves change place at once.

---

## 7. Metadata in the GLB

The one change to the Python side, and the reason the viewer can be exact rather
than clever.

### What was added

| File | Change |
| --- | --- |
| `modules/blender/metadata.py` | **new** — classification and the scene manifest |
| `modules/blender_generator.py` | import, one `tag_scene()` call, `export_extras=True` |
| `modules/blender_furniture.py` | two lines: `archx3d_group`, `archx3d_room` |

It creates no geometry, changes no material, moves nothing and alters no
lighting. **A build with it and a build without it render identically.** The
tagging call is wrapped so a failure prints a warning and the export proceeds.

### Per-object properties

```python
obj["archx3d_kind"]       # roof | wall | floor | opening | structure |
                          # furniture | decor | appliance | light | unknown
obj["archx3d_room"]       # scene-graph room id
obj["archx3d_id"]         # scene-graph object id
obj["archx3d_category"]   # catalogue category, e.g. "sofa"
obj["archx3d_group"]      # furniture | decor | appliance
obj["archx3d_confidence"] # detection confidence
```

Objects the builder adds round the walls carry an `archx3d_part` as well. The
kind alone is enough to show, hide and collide with them:

| Object | Kind | `archx3d_part` |
| --- | --- | --- |
| `Roof.<storey>` | `roof` | `roof` — slab and upstand |
| `Trim.<storey>` | `structure` | `trim` — skirting, casings, sills |
| `Guards.<storey>` | `structure` | `guard` — railings |
| `Columns.<storey>` | `structure` | columns standing clear of the walls |
| `Thresholds.<storey>`, `ShaftFloors.<storey>` | `floor` | — |
| `FixedDoors.<storey>` | `opening` | — doors on to a shaft with no floor; they do not open |
| `Ground` | `floor` | `ground` — belongs to no storey |

A storey that repeats another has nodes of its own over the same meshes.

`export_extras=True` carries these into glTF node `extras`, which `GLTFLoader`
puts on `object.userData`. Without that flag the properties were written and
silently dropped — they already existed in the `.blend` for debugging.

### The scene manifest

```json
{
  "version": "1.0",
  "generator": "archx3d",
  "up_axis": "Y",
  "units": "metre",
  "rooms": [
    {
      "id": "room_a",
      "name": "Living Room",
      "room_type": "living_room",
      "style": "modern",
      "area_m2": 24.0,
      "ceiling_height": 2.7,
      "bounds_min": [0.0, 0.0],
      "bounds_max": [6.0, 4.0],
      "polygon": [[0,0], [6,0], [6,4], [0,4]],
      "connected_to": ["room_b"],
      "object_count": 9
    }
  ]
}
```

Stored as a JSON string on `bpy.context.scene["archx3d"]`, because Blender
custom properties hold scalars and strings rather than nested structures. It
arrives on `gltf.scene.userData.archx3d`.

### Coordinates

Room coordinates are **Blender plan metres**, +Z up — the frame the scene graph
and `geometry.json` use. The GLB itself is **Y-up**, because the exporter
converts. One function bridges them, and it exists in exactly one place:

```ts
// lib/viewer/bounds.ts
planToViewer(x, y, height) => [x, height, -y]
```

Getting this backwards mirrors the building, which is subtle enough to survive a
casual look. `up_axis` in the manifest records what the *file* ended up as, so
the viewer never has to assume.

### Graceful absence

Every consumer degrades:

| Missing | Consequence |
| --- | --- |
| `archx3d_kind` | Classification falls to name, hierarchy, then geometry |
| `archx3d_room` | Room highlight does nothing; navigation still flies |
| The whole manifest | Room list and minimap disappear; toolbar buttons disable with a tooltip saying why |
| All metadata | Full viewer, roof detected geometrically |

An older GLB opens and works. The settings panel reports what fraction of meshes
were classified from metadata versus inferred, and warns below 50% — because
that changes what the user should expect from the roof toggle.

---

## 8. View modes

Visibility only. Nothing is refetched, re-parsed, rebuilt or re-uploaded to the
GPU, so switching costs one traversal of a pre-built index — well under a
millisecond on a large model.

| Mode | Shows | Roof |
| --- | --- | --- |
| **Full building** | everything | user's choice |
| **Interior** | everything | forced off |
| **Structure** | walls, slabs, roof, columns, openings | user's choice |
| **Furniture** | furniture, decor, appliances, **and the floor** | off |
| **Lighting** | luminaires **and the floor** | off |
| **Wireframe** | everything, as edges | user's choice |

Furniture and Lighting keep the floor deliberately: furniture floating in a void
is disorienting and tells you nothing about where it sits, and a light with no
surface to fall on reads as a bug.

Luminaire *fixtures* appear in Lighting mode as well as the punctual lights,
because a category like `pendant_light` is grouped as decor by the catalogue but
is a light to anyone looking at it.

### Wireframe and shared materials

The generator shares one material across every wall and every object of a given
species, so a per-mesh wireframe flag would toggle far more than the mesh it was
set on. Wireframe is applied per **material**, over a de-duplicated set, with
every original value recorded so exiting restores exactly what was there.

Every visibility effect restores what it changed on cleanup, so a fast sequence
of mode changes can never strand a mesh hidden.

---

## 9. Rooms and the minimap

### Floors

`lib/viewer/floors.ts` puts every mesh on a storey: by `archx3d_elevation`, else
by the elevation of its room, else by its height; never by its mesh, which
several storeys may share. The room list then chooses one floor, to be drawn
alone, or with everything under it, with the ceiling over it taken off. Floors
are hidden by layer, because the view modes and the roof toggle own `visible`.
On foot the whole building is drawn. Labels are the rooms' optional
`level_name`; without it, "Level 1" upwards.

Elevations are measured from the ground floor. With a basement the model starts
below that, so heights go through `datumOf`, and the ground outside has a pit
where the basement is.

Both are driven by the scene manifest, and both disappear entirely without it —
not an empty list or a "no rooms found" message. An empty panel invites the user
to work out what they did wrong; an absent one simply is not part of the
interface for that model.

### Navigation

Clicking a room flies the camera over ~1.15 s with an ease-in-out curve.
Where it flies to depends on the mode:

- **Walk** — stand at the room's short end looking down it, dropped onto the
  floor.
- **Orbit** — look at the room from above and outside. Standing *in* it would
  bury the camera in the worktop and the user would have to zoom out to work out
  what happened.

Selecting a room dims everything outside it to 12% opacity, with `depthWrite`
off so dimmed geometry does not occlude what is behind it. Walls and floors keep
their opacity — dimming the enclosure of the room you are looking into removes
the very thing that makes it a room.

### Minimap

An SVG plan, not a second WebGL view. A second camera would mean a full render
pass over the scene every frame for a 160-pixel widget; the manifest already
carries polygons and bounds in metres, so the map is drawn from data.

The marker is a dot **and a view cone**. The cone matters more: position alone
leaves the user working out which way they are facing from the 3D view, which is
exactly the question a minimap exists to answer.

Rooms are clickable. The room you are standing in is highlighted green and
labelled "here" in the list. Selecting a room in orbit fades the others: each
faded mesh gets its own dimmed copy of its material, because rooms share
materials and fading the original would fade the selected room too. Walk mode
never fades anything.

---

## 9a. Lighting

The viewer and the Blender build share one lighting model
(`modules/lighting_config.py`, presets in `modules/lighting_presets.json`,
copied to `web/lib/viewer/lightingPresets.json` and held identical by a test).
The sun button (**L**) opens `LightingPanel`:

- **Presets** — *As built* (the lighting recorded in the GLB manifest, 1.2+),
  Daylight, Overcast, Golden hour, Evening, Night, Studio. Editing anything
  makes it *Custom*.
- **Sun** — on/off, direction (bearing from the top of the drawing), height,
  strength, colour temperature. Rendered by `Lighting.tsx` as one
  shadow-casting directional light; kept mounted at intensity 0 when off so
  shaders never recompile.
- **Sky and surroundings** — hemisphere sky fill and colour, HDRI, ambient.
- **Lamps** — the model's own point/spot lights: on/off, brightness,
  recolour, plus an optional headlight.
- **Camera** — exposure and tone mapping (ACES, AgX, Neutral, Linear).

**The GLB's lights are never rendered directly.** `LightRig.tsx` moves every
file light to render layer 31. A fixed pool of 8 proxy point lights (6 on a
model the quality plan reduced) stands in for the lamps nearest the camera,
re-chosen as it moves. A 250-room model exports 250 lamps, which would
exceed the fragment shader's uniform budget; a fixed pool also means the
shader never recompiles mid-walk. The file's directional light is replaced by
the viewer's sun, aimed and scaled from the manifest's lighting — or, for a
file older than manifest 1.2, from that light converted out of lux (glTF
directional intensity is W/m² × 683; three.js would otherwise read a 3 W/m²
sun as 2049).

Units: preset sun strength (Blender W/m²) × 0.383 = viewer intensity, so the
old generic rig's 3.0 sun is the viewer's historical 1.15; sky strength ×
0.35 = hemisphere intensity; lamps are in watts after `lights.ts` undoes the
exporter's W→cd conversion, and a preset scales them *relative to* the power
the build already applied. Interiors are lit by lamps far closer to a surface
than the sun's scale expects, so `lampExposure` brings a building's typical lamp
down to `TYPICAL_LAMP_LIMIT` and scales the rest with it; relative brightness
between rooms is kept.

## 10. Performance

### Measured

| Route | Size | First load JS |
| --- | --- | --- |
| `/viewer` | 2.85 kB | **109 kB** |
| `/new`, `/generate/[job_id]`, `/` | unchanged | unchanged |

The 3D stack is behind `next/dynamic` with `ssr: false`, so it does not enter
the route's initial bundle. Imported statically it made `/viewer` 355 kB and
461 kB first-load; deferred, the shell paints from 109 kB, a skeleton explains
the wait, and the ~350 kB of three.js, drei and the BVH streams in behind it.

On a cold cache that is the difference between a blank page for a second and a
page that responds at once — and it matters most precisely when it is slowest,
because the model download that follows is the part the user actually has to
wait for.

No other route gained a byte.

### The budget that actually binds: draw calls

A generated building is the opposite shape to a game asset — very few
triangles, very many objects. A real 124-room plan measures:

| | | |
| --- | --- | --- |
| Triangles | 114,072 | trivial; a laptop GPU eats millions |
| **Draw calls** | **1,075** | the actual cost |
| Meshes | 448 | one per object, no instancing |
| Textures | 0 | — |

Each object is a separate draw call with its own state change, and in a browser
every one crosses from JavaScript into WebGL. Tuning by *polygon* count — the
usual instinct — would conclude this scene is cheap and change nothing.

Shadows double it: a shadow-casting light re-renders every object into the depth
map before the visible pass, so this scene costs ~2,150 draw calls per frame
plus a 4-megapixel depth render, and at `dpr` 2 on a HiDPI display the visible
pass covers four times the pixels.

### Adaptive quality

`lib/viewer/quality.ts` reads the model's object count and steps down:

| Objects | Shadows | DPR | Shadow map |
| --- | --- | --- | --- |
| < 200 | as configured | 1–2 | 2048² |
| 200–599 | **off** | 1–1.5 | 1024² |
| ≥ 600 | **off** | 1 | 1024² |

Every reduction is **reported** in the viewer's toast, naming the object count.
Silently rendering a worse image than the user configured is how a viewer gets
blamed for looking bad. The behaviour is a setting (*Adapt quality to model
size*), so it can be turned off.

**Merging geometry by material is deliberately not done**, though it is by far
the largest theoretical win — 1,075 draw calls would become ~26. The roof
toggle, view modes and room navigation all work by hiding individual objects,
which a merged mesh cannot do. Losing the product's defining features to gain
frame rate is the wrong trade; cutting per-frame *passes* is the right one.

### Repeated floors

`repeats.ts` draws meshes with the same geometry and material as instances of
one while the whole building is shown, so draw calls follow the plans that were
drawn and not the floors that were built: the 40-storey fixture has over 160
meshes and 6 draws besides its doors. The quality plan judges draws, not meshes.
Glass is left out, since panes are sorted one by one, and so is everything while
one floor or room is picked out.

### Doors and windows

A leaf must stay its own object to move, and each is a panel, a handle and often
a pane. `openingBatches.ts` draws them all as one `BatchedMesh` per material, so
they add a handful of draw calls and do not push a house over the object count at
which shadows are turned off. Measured on a synthetic five-storey building with
240 doors and 260 windows (`tests/fixtures/openingsGlb.cjs --large`), walking,
1400 × 900, AMD integrated graphics, frame rate uncapped:

| | Draw calls per frame | Frame rate |
| --- | --- | --- |
| Leaves as separate meshes | 1,322 | 67–77 fps |
| Batched | 458 | 126–130 fps |

### Techniques in use

| Technique | Effect |
| --- | --- |
| Route-level code splitting | Other pages carry none of this |
| Lazy, client-only viewer | Instant first paint; no wasted SSR of a canvas |
| Index once at load | Mode switches are lookups, not traversals |
| `frameloop="demand"` in orbit | A model being *looked at* renders once, not 60×/s |
| Adaptive quality | Drops the shadow pass on scenes where it doubles the cost |
| Frustum culling | On for every mesh |
| Precomputed bounding volumes | No first-frame hitch deriving them lazily |
| Merged collision geometry | One BVH, positions only |
| Batched leaves | Every door and window leaf in one draw call per material |
| Scratch objects in frame loops | No per-frame allocation, so no GC stutter |
| External settings store | Frame code never triggers a render |
| Throttled probes | FPS 2 Hz, pose 15 Hz and only on movement |
| Explicit disposal | Geometries, materials and textures freed on model change |
| `dpr={[1, 2]}` | Caps device pixel ratio on 3× phones |
| `powerPreference: "high-performance"` | Asks a dual-GPU laptop for the discrete chip |

### Disposal

Three.js does not garbage-collect GPU resources. Dropping a reference to a
`Scene` leaves its geometries, materials and textures resident until the context
is lost. `disposeScene` walks the model and disposes every one, on model change
and on unmount; skipping it leaks tens of megabytes per model viewed.

### Compression support

Draco, Meshopt and KTX2 are all wired into the loader even though the current
Blender export uses none of them. They cost nothing when absent — a decoder is
only fetched if the file references the extension — and mean a future exporter
change needs no viewer change.

Decoders come from a CDN, pinned to the `three` version we build against. To
self-host, copy `node_modules/three/examples/jsm/libs/draco/` and `.../basis/`
into `public/` and change `DRACO_PATH` and `KTX2_PATH` in `useGLTFModel.ts`.

### Shadows

One shadow-casting directional light, not several. Shadow maps are the single
most expensive thing a WebGL scene can do, and a building has large flat
surfaces where a second map buys almost nothing. The shadow camera's frustum and
bias are derived from the model's radius, so texel density stays roughly
constant whether it is a 6 m flat or a 60 m office.

Shadows are the first thing to turn off if the frame rate drops; the settings
panel says so.

---

## 11. Testing

```bash
cd web && npm test          # 256 tests, ~5 s with the compile
cd web && npm run typecheck
cd web && npm run build
python -m pytest tests/test_blender_metadata.py -q   # 26 tests
```

### What is covered

| Area | Examples |
| --- | --- |
| Classification | metadata beats name; `ceiling_fan` is not the ceiling; `.001` suffixes; unknown kinds fall through |
| Roof inference | accepts a ceiling; rejects floors, walls, shelves, **and mezzanines** |
| View modes | roof composition with the toggle; furniture keeps the floor |
| Framing | targets the centre; clears the building; pulls back on portrait; survives a degenerate box |
| Movement | diagonals normalised; run multiplier; **frame-rate independence**; fall speed capped; jump ignored when disabled |
| Sub-stepping | one step at walking pace; more after a stall; capped |
| Manifest | JSON string and object forms; corrupt input; rooms with no polygon; sorting |
| Settings | clamping; one bad field does not lose the rest; malformed saved cameras rejected |
| Doors and windows | positions worked out by hand for each motion, both hands, angled walls and upper storeys; walking through each; closing on a walker from every spot in the doorway |
| Python | every classification path; manifest shape; JSON-serialisability |

Two tests are worth pointing at specifically:

**Frame-rate independence.** One 1/30 s damping step must land in exactly the
same place as two 1/60 s steps. Without it the camera accelerates faster on a
144 Hz display, which is the most common cause of movement that "feels different
on my machine".

**The mezzanine.** A flat, broad plate at mid height must *not* be classified as
a roof. It is the false positive that would matter most — hiding a floor the
user is standing on.

### What is not unit-tested, and why

The BVH solver, pointer lock, WebGL rendering and the loader all need a browser.
Mocking them would test the mock. They are covered by the manual checklist
below, and the *decisions* they depend on — capsule dimensions, sub-step counts,
velocity integration — are pure and are tested.

### Manual checklist

- [ ] Model loads; progress bar advances; byte counts are right
- [ ] Backend stopped → error names the unreachable origin, Retry works
- [ ] Wrong URL → error says the model may not have been generated
- [ ] Building is framed on load, whatever its size
- [ ] Orbit: rotate, pan, zoom; cannot roll under the floor
- [ ] Roof toggle fades; interior visible; ceiling fan still present
- [ ] All six view modes; wireframe restores materials on exit
- [ ] Walk: click locks, WASD moves, Shift runs, Esc releases
- [ ] Cannot walk through walls, doors, columns or the roof
- [ ] Walking into a wall at an angle slides
- [ ] Orbit: clicking a door opens it; dragging from a door only orbits
- [ ] Walk: looking at a door shows the hint; E and click both work; walk through
- [ ] Press E on an open door from inside its doorway → it waits, then closes
- [ ] Doors and windows list: Open all, Close all, each switch by keyboard
- [ ] Alt-tab while holding W → camera stops
- [ ] Room list flies and highlights; minimap cone points the right way
- [ ] Reset camera returns to the fitted view
- [ ] Screenshot downloads a correct PNG
- [ ] Fullscreen keeps the overlays
- [ ] Reload resumes the last camera position
- [ ] A GLB with no metadata still opens; room controls disable with a tooltip

---

## 12. Configuration and deployment

### Model URLs

| Route | Source | Model |
| --- | --- | --- |
| `/viewer?project_id=…` | wizard | `/api/projects/{id}/model.glb` |
| `/viewer?job_id=…` | one-shot `/api/generate` | `/output/model.glb?job={id}` |

The one-shot pipeline writes to the shared `output/` directory, so two runs
produce the same URL. The job id is appended as a cache buster — without it a
user's second model is served from the first one's cache.

Opening `/viewer` with neither parameter shows a page explaining what is missing
and offering both ways to get a model, rather than 404-ing on a route that
legitimately exists.

### CORS

`server.py` already allows `localhost:3000` and `127.0.0.1:3000`. A deployment
on another origin must add it to the CORS list, or the model fetch fails with a
network error — which `describeLoadError` reports as an unreachable origin.

### Environment

`NEXT_PUBLIC_API_BASE_URL` (default `http://localhost:8000`) is the only
variable, and is shared with the rest of the app.

### Browser support

WebGL 2, `PointerLockControls` and the Fullscreen API — Chrome, Edge, Firefox
and Safari 15+. Pointer lock on iOS Safari is unavailable, so walk mode is
effectively desktop-only there; orbit mode works everywhere and is the default.

---

## 13. Future extensions

Ordered by value against effort. Each names the seam that already exists for it.

| Extension | Where it plugs in |
| --- | --- |
| **Measurement tool** | A raycast against the existing BVH; two clicks and a label |
| **Section planes** | `THREE.Plane` clipping in `Lighting`/renderer settings; the classification index already knows what to cut |
| **Object inspection** | `byKind`/`byRoom` already carry `archx3d_id`; a click-to-select panel could show confidence and provenance from the review payload |
| **Saved viewpoints** | The `ViewPoint` records in the scene graph are already exported; add them to the manifest and list them beside rooms |
| **Reference comparison** | Fly to a stored `ViewPoint` and blend the reference photograph over the render — the evaluation engine already pairs them |
| **Multi-floor** | `RoomInfo` gains a `level`; the room list groups by storey and the minimap switches |
| **Annotations** | Persist to the project, render as sprites |
| **Daylight study** | The manifest could carry `daylight_direction` from `LightingEnvironment`; drive the sun from a time slider |
| **VR** | `@react-three/xr` over the same scene; walk mode's capsule already models a body |
| **Progressive loading** | Split the GLB per level or per room; the index is already built incrementally |

### Deliberately not planned

| Not doing | Why |
| --- | --- |
| Editing geometry in the viewer | The scene graph is the source of truth and the wizard is where it is edited. A second editor is a second vocabulary. |
| A second renderer backend | One WebGL viewer is enough until there is a second real need. |
| Server-side rendering of the canvas | No WebGL, no `localStorage`, no pointer lock — the markup is thrown away on hydration. |

---

## Related

- [`APPEARANCE.md`](APPEARANCE.md) — how Blender builds the materials and lighting the viewer displays.
- [`EDITOR.md`](EDITOR.md) — the review step, where the scene graph is edited before it is built.
- [`RENDER_PIPELINE.md`](RENDER_PIPELINE.md) — the deterministic preview renders the evaluation engine scores.
- [`ARCHITECTURE.md`](ARCHITECTURE.md) §19 — where a browser viewer sits in the v2 architecture.
