"""
ArchX3D — Blender 3D Generator
================================
Runs inside Blender's Python environment (bpy).
Reads building.json + scene_graph.json + config.json and generates:
  - every storey of every building in the validated architectural model:
    walls with their openings cut, floors on the real footprint, ceilings
  - Materials from the observed room finishes
  - Procedural furniture and decor from the vision scene graph
  - Luminaires recovered from the reference imagery
  - Camera orbit animation
  - Exports: .glb (web) + .blend (editing)

Data sources, in order of preference:
  1. ``data/scene_graph.json`` — the vision pipeline's output (furnished)
  2. ``data/styling.json``     — the legacy text-only styling (colours only)
  3. built-in defaults

Invoked headless: blender --background --python blender_generator.py
"""

import bpy
import bmesh
import contextlib
import json
import logging
import os
import sys
import math

# ---------------------------------------------------------------------------
# Path Configuration
# ---------------------------------------------------------------------------

# Where the code lives, which is always this file's own directory.
MODULES_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(MODULES_DIR)

# Where the data lives, which is usually the project but not always, in order
# of decreasing specificity:
#
#   ARCHX3D_BASE_DIR   the optimiser's working copy. It rebuilds a mutated
#                      scene graph many times over and must not overwrite the
#                      project's own data/ and output/ while doing it.
#   ARCHX3D_DATA_ROOT  the desktop build's writable root. This script runs in
#                      Blender's interpreter, so it cannot import app_paths to
#                      ask; the launcher exports the answer instead. Without
#                      it PROJECT_DIR would be the read-only bundle directory
#                      and no build would ever find its geometry.
#   PROJECT_DIR        a source checkout, where code and data sit together.
BASE_DIR = (
    os.environ.get('ARCHX3D_BASE_DIR')
    or os.environ.get('ARCHX3D_DATA_ROOT')
    or PROJECT_DIR
)
DATA_DIR = os.path.join(BASE_DIR, 'data')
OUTPUT_DIR = os.path.join(BASE_DIR, 'output')
# The validated architectural model, and the only geometry this script builds
# from: walls with measured thicknesses, rooms as polygons, openings as holes,
# storeys with their placement and elevation. geometry.json is a projection of
# it for the 2D vision and furnishing stages and is not read here.
BUILDING_PATH = os.path.join(DATA_DIR, 'building.json')
STYLING_PATH = os.path.join(DATA_DIR, 'styling.json')
SCENE_GRAPH_PATH = os.path.join(DATA_DIR, 'scene_graph.json')
# Configuration follows the project, not the working copy: a run's settings
# are the project's settings.
CONFIG_PATH = os.path.join(PROJECT_DIR, 'config.json')
OUTPUT_GLB_PATH = os.path.join(OUTPUT_DIR, 'model.glb')
OUTPUT_BLEND_PATH = os.path.join(OUTPUT_DIR, 'scene.blend')

# Blender's bundled Python does not see the project on sys.path.
if MODULES_DIR not in sys.path:
    sys.path.insert(0, MODULES_DIR)

# The vision modules imported here are deliberately stdlib-only so they load
# inside Blender. If they are unavailable the generator still runs, producing
# the unfurnished architectural shell.
try:
    import blender_build
except ImportError as _exc:  # pragma: no cover - depends on install layout
    print(f"[WARN] blender_build unavailable ({_exc}); falling back to segments.")
    blender_build = None

try:
    import blender_furniture
    from vision import assets as vision_assets
    from vision import catalog as vision_catalog
    from vision.schema import SceneGraph
    # The appearance layer: species materials, palette tinting, style policy,
    # lighting reconstruction and viewpoint cameras. Split out of this file so
    # each concern is separately readable and the bpy-free parts are testable.
    from blender import camera as bl_camera
    from blender import lighting as bl_lighting
    from blender import materials as bl_materials
    from blender import metadata as bl_metadata
    from blender import styles as bl_styles
    from blender import surfaces as bl_surfaces
    VISION_AVAILABLE = True
except ImportError as _exc:  # pragma: no cover - depends on install layout
    print(f"[WARN] Vision modules unavailable ({_exc}); furniture will be skipped.")
    VISION_AVAILABLE = False

# ---------------------------------------------------------------------------
# Default Configuration
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "wall_height": 3.0,
    "wall_thickness": 0.15,
    "render": {
        "resolution_x": 960,
        "resolution_y": 540,
        "frames": 120,
        "fps": 24,
        "engine": "EEVEE"
    },
    "export": {
        "glb": True,
        "blend": True
    },
    "generate_ceiling": True,
    "generate_floor": True
}

DEFAULT_WALL_COLOR = "#ECE9E2"   # Off-white
DEFAULT_FLOOR_COLOR = "#D7CCC8"  # Warm taupe
DEFAULT_CEILING_COLOR = "#FAFAFA"  # Near-white

#: What the parts of a building are finished with when neither a photograph nor
#: the styling says: ``(colour, roughness, metallic)``. Plain, and light enough
#: outside to read the shape of the building by its shadows.
FINISHES = {
    "exterior": ("#DDD6C9", 0.90, 0.0),
    "plinth": ("#8E877C", 0.90, 0.0),
    "trim": ("#C9C4BA", 0.85, 0.0),
    "stone": ("#A9A399", 0.70, 0.0),
    "roof": ("#A3A09A", 0.95, 0.0),
    "ground": ("#8F9388", 1.00, 0.0),
    "skirting": ("#F1EEE8", 0.55, 0.0),
    "tread": ("#B7AFA3", 0.60, 0.0),
    "metal": ("#4A4E52", 0.45, 0.6),
    "steel": ("#A9ADB0", 0.35, 0.7),
    "tiles": ("#E9EBE8", 0.25, 0.0),
    "glass": ("#BFD9E8", 0.05, 0.0),
    "door": ("#8A6244", 0.55, 0.0),
    "frame": ("#ECE7DF", 0.50, 0.0),
}

#: Floors that go with what a room is for, when nobody has said otherwise: tiles
#: where there is water, paving outdoors, concrete under cars. The rest get the
#: building's own floor.
ROOM_FLOORS = {
    "bathroom": ("floor_small_tiles", "#D3D6D3", 0.35, "small_tiles"),
    "laundry": ("floor_small_tiles", "#D3D6D3", 0.35, "small_tiles"),
    "utility": ("floor_tiles", "#DAD5CB", 0.35, "floor_tiles"),
    "kitchen": ("floor_tiles", "#DAD5CB", 0.35, "floor_tiles"),
    "balcony": ("paving", "#B5ADA0", 0.85, "paving"),
    "terrace": ("paving", "#B5ADA0", 0.85, "paving"),
    "porch": ("paving", "#B5ADA0", 0.85, "paving"),
    "patio": ("paving", "#B5ADA0", 0.85, "paving"),
    "garage": ("concrete_floor", "#A5A39E", 0.90, None),
}

#: How a floor of each family of material is laid.
LAID_AS = {"wood": "boards", "laminate": "boards", "tile": "floor_tiles",
           "marble": "floor_tiles", "granite": "floor_tiles", "ceramic": "floor_tiles",
           "stone": "paving"}


# ---------------------------------------------------------------------------
# Utility Functions
# ---------------------------------------------------------------------------

def ensure_output_dir():
    if not os.path.exists(OUTPUT_DIR):
        os.makedirs(OUTPUT_DIR)


def clean_scene():
    """Wipe the entire Blender scene to a blank slate."""
    bpy.ops.wm.read_factory_settings(use_empty=True)


def hex_to_linear_rgb(hex_str):
    """Convert hex color string (#RRGGBB) to Blender Linear RGB (R, G, B, A)."""
    hex_str = hex_str.lstrip('#')
    if len(hex_str) == 3:
        hex_str = ''.join([c * 2 for c in hex_str])

    r = int(hex_str[0:2], 16) / 255.0
    g = int(hex_str[2:4], 16) / 255.0
    b = int(hex_str[4:6], 16) / 255.0

    def srgb_to_linear(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return (srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), 1.0)


# ---------------------------------------------------------------------------
# Material Creation
# ---------------------------------------------------------------------------

def create_material(name, hex_color, roughness=0.5, metallic=0.0):
    """Create a Principled BSDF material from a hex color."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    nodes.clear()

    bsdf = nodes.new(type='ShaderNodeBsdfPrincipled')
    bsdf.location = (0, 0)
    bsdf.inputs['Base Color'].default_value = hex_to_linear_rgb(hex_color)
    bsdf.inputs['Roughness'].default_value = roughness
    bsdf.inputs['Metallic'].default_value = metallic

    node_output = nodes.new(type='ShaderNodeOutputMaterial')
    node_output.location = (400, 0)

    mat.node_tree.links.new(bsdf.outputs['BSDF'], node_output.inputs['Surface'])
    return mat


# ---------------------------------------------------------------------------
# Data Loading
# ---------------------------------------------------------------------------

def load_config():
    """Load config.json or return defaults."""
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, 'r') as f:
                user_config = json.load(f)
            # Merge with defaults (shallow)
            config = {**DEFAULT_CONFIG, **user_config}
            # Deep merge for nested dicts
            for key in ["render", "export"]:
                if key in DEFAULT_CONFIG and key in user_config:
                    config[key] = {**DEFAULT_CONFIG[key], **user_config[key]}
            print(f"[CONFIG] Loaded from {CONFIG_PATH}")
            return _with_overrides(config)
        except Exception as e:
            print(f"[WARN] Failed to load config: {e}. Using defaults.")
    return _with_overrides(DEFAULT_CONFIG.copy())


def _with_overrides(config):
    """Apply the per-run overrides main.py passes through the environment.

    This script runs in Blender's interpreter and never sees main.py's
    arguments, so ``--wall-height`` arrives as ``ARCHX3D_WALL_HEIGHT``.
    """
    raw = os.environ.get("ARCHX3D_WALL_HEIGHT")
    if raw:
        try:
            height = float(raw)
        except ValueError:
            height = None
        if height is not None and 1.5 <= height <= 20.0:
            config["wall_height"] = height
            print(f"[CONFIG] wall height {height:g} m (this run's override)")
        else:
            print(f"[WARN] Ignoring ARCHX3D_WALL_HEIGHT={raw!r}")
    return config


def load_building():
    """Load the validated architectural model — required.

    There is no fallback. The generator this replaced would extrude
    ``geometry.json``'s segments when no model was present, which is a second,
    unvalidated reading of the drawing; a build with no model is refused, and
    the fix is to run the reconstruction.
    """
    if blender_build is None:
        print("[ERROR] blender_build is unavailable; cannot build the model")
        sys.exit(1)
    building = blender_build.load_building(BUILDING_PATH)
    if building is None:
        print(f"[ERROR] {BUILDING_PATH} not found or not an architectural model. "
              "Run the reconstruction (main.py or modules/recon/pipeline.py) first.")
        sys.exit(1)
    storeys = list(blender_build.iter_levels(building))
    units = (building.get("units") or {}).get("unit_name", "?")
    print("[BUILDING] %s: %d building(s), %d storey(s), %d walls, %d rooms, "
          "%d openings, units %s, status %s"
          % (os.path.basename(BUILDING_PATH),
             len({b.get("id") for b, _ in storeys}), len(storeys),
             sum(len(l.get("walls", [])) for _, l in storeys),
             sum(len(l.get("rooms", [])) for _, l in storeys),
             sum(len(l.get("openings", [])) for _, l in storeys),
             units, (building.get("validation") or {}).get("status", "?")))
    buildable, reason = blender_build.check_buildable(building)
    if not buildable:
        # Should be unreachable: the pipeline refuses to write a model that
        # failed. Refusing again here rather than building it anyway keeps that
        # guarantee true even if something wrote the file by another route.
        print(f"[ERROR] building.json is not buildable ({reason}); refusing to build")
        sys.exit(1)
    for item in building.get("review") or []:
        print("[REVIEW] %s: %s" % (item.get("code"), item.get("message")))
    return building


def apply_storey_transforms(building, graph):
    """Move everything placed in a room by the 2D stages onto that room's storey.

    Furniture, luminaires and viewpoint cameras are positioned in plan metres
    as the storey was drawn on the sheet. The shell was moved by the storey's
    placement and raised by its elevation; this applies the same transform to
    what stands in its rooms, so a bed drawn on the first-floor plan ends up
    on the first floor. A single-storey model has nothing to move.
    """
    transforms = blender_build.room_transforms(building)
    if not transforms or all(t == (0.0, 0.0, 0.0) for t in transforms.values()):
        return 0
    room_of = {}
    if graph is not None:
        room_of = {o.id: o.room_id for o in graph.objects if o.room_id}
        room_of.update({lt.id: lt.room_id for lt in graph.lights if lt.room_id})
    moved = 0
    for obj in bpy.data.objects:
        if obj.parent is not None or obj.get("archx3d_level"):
            continue
        room = obj.get("archx3d_room") or obj.get("archx3d_room_id") or \
            room_of.get(obj.get("archx3d_id", ""))
        t = transforms.get(room)
        if not t or t == (0.0, 0.0, 0.0):
            continue
        obj.location = (obj.location[0] + t[0], obj.location[1] + t[1],
                        obj.location[2] + t[2])
        moved += 1
    print(f"[BUILDING] moved {moved} room object(s) onto their storeys")
    return moved


def load_styling():
    """Load styling.json — optional. Returns None if unavailable."""
    if not os.path.exists(STYLING_PATH):
        print("[INFO] No styling.json found. Using default materials.")
        return None
    try:
        with open(STYLING_PATH, 'r') as f:
            return json.load(f)
    except Exception as e:
        print(f"[WARN] Failed to load styling: {e}. Using defaults.")
        return None


def load_scene_graph():
    """Load the vision scene graph — optional. Returns None if unavailable."""
    if not VISION_AVAILABLE or not os.path.exists(SCENE_GRAPH_PATH):
        return None
    try:
        graph = SceneGraph.load(SCENE_GRAPH_PATH)
    except Exception as e:
        print(f"[WARN] Failed to load scene_graph.json: {e}")
        return None

    print(f"[SCENE] Loaded scene graph v{graph.schema_version}: "
          f"{graph.room.room_type} ({graph.room.style}), "
          f"{len(graph.objects)} objects, {len(graph.lights)} lights")
    return graph


# ---------------------------------------------------------------------------
# Lighting & Camera
# ---------------------------------------------------------------------------

def setup_lighting(center_x, center_y, max_dim, config):
    """Set up a 3-point lighting system for architectural visualization.
    
    - Key Light: Main sun light (warm, angled)
    - Fill Light: Softer area light (cool, opposite side)
    - Rim Light: Back light for edge definition
    - World: Neutral sky background
    """
    scene = bpy.context.scene
    wall_height = config.get("wall_height", 3.0)

    # --- Key Light (Sun) ---
    bpy.ops.object.light_add(
        type='SUN',
        location=(center_x + max_dim, center_y + max_dim, max_dim * 2)
    )
    key_light = bpy.context.object
    key_light.name = "KeyLight"
    key_light.data.energy = 3.0
    # Warm tint
    key_light.data.color = (1.0, 0.95, 0.9)

    # --- Fill Light (Area) ---
    bpy.ops.object.light_add(
        type='AREA',
        location=(center_x - max_dim * 0.8, center_y - max_dim * 0.5, wall_height * 0.8)
    )
    fill_light = bpy.context.object
    fill_light.name = "FillLight"
    fill_light.data.energy = 50.0  # Area lights need higher energy
    fill_light.data.size = max_dim * 0.5
    # Cool tint
    fill_light.data.color = (0.85, 0.9, 1.0)

    # --- Rim Light (Point) ---
    bpy.ops.object.light_add(
        type='POINT',
        location=(center_x, center_y + max_dim * 1.5, wall_height * 1.5)
    )
    rim_light = bpy.context.object
    rim_light.name = "RimLight"
    rim_light.data.energy = 200.0
    rim_light.data.color = (1.0, 1.0, 1.0)

    # --- World Background ---
    world = bpy.data.worlds.new("World")
    scene.world = world
    world.use_nodes = True
    bg_node = world.node_tree.nodes["Background"]
    bg_node.inputs[0].default_value = (0.85, 0.9, 0.95, 1.0)  # Soft sky blue
    bg_node.inputs[1].default_value = 0.5  # Subdued so scene lighting dominates

    print("[OK] 3-point lighting configured (Key + Fill + Rim + World)")


def iter_action_fcurves(action):
    """Yield an Action's F-Curves across Blender API generations.

    Blender 4.4 moved F-Curves under Action layers → strips → channelbags, and
    5.0 removed the flat ``action.fcurves`` accessor entirely. Handle both so
    the orbit animation works on either.
    """
    if action is None:
        return

    flat = getattr(action, "fcurves", None)
    if flat is not None:
        for fcurve in flat:
            yield fcurve
        return

    for layer in getattr(action, "layers", []) or []:
        for strip in getattr(layer, "strips", []) or []:
            for bag in getattr(strip, "channelbags", []) or []:
                for fcurve in getattr(bag, "fcurves", []) or []:
                    yield fcurve


def set_linear_interpolation(obj):
    """Force LINEAR interpolation on every keyframe of an object."""
    anim = getattr(obj, "animation_data", None)
    if not anim or not anim.action:
        return

    count = 0
    for fcurve in iter_action_fcurves(anim.action):
        for keyframe in fcurve.keyframe_points:
            keyframe.interpolation = 'LINEAR'
            count += 1

    if count == 0:
        print("[WARN] Could not reach keyframes to set linear interpolation; "
              "the orbit may ease in and out.")


def setup_camera_and_animation(center_x, center_y, max_dim, config, graph=None):
    """Build the walkthrough orbit plus a camera per stored reference viewpoint.

    The viewpoint cameras are not made active. They exist so a preview can be
    rendered from each and compared against the photograph it was fitted to —
    see ``vision.similarity``.
    """
    if not VISION_AVAILABLE:
        return None

    cameras = bl_camera.build(graph, center_x, center_y, max_dim, config)

    for note in cameras.notes:
        print(f"[CAMERA] {note}")
    print(f"[CAMERA] {cameras.summary()}")

    for image_id, camera in sorted(cameras.by_image.items()):
        print(f"[CAMERA]   {camera.name}: reproduces {camera['archx3d_source_image']}")

    return cameras.walkthrough


# ---------------------------------------------------------------------------
# Render Settings
# ---------------------------------------------------------------------------

def setup_render(config):
    """Configure the render engine and settings."""
    scene = bpy.context.scene
    render_cfg = config.get("render", {})

    # Engine selection — handle Blender 4.x/5.x naming
    engine = render_cfg.get("engine", "EEVEE").upper()
    if engine == "EEVEE":
        # The same renderer under two names: BLENDER_EEVEE_NEXT in Blender
        # 4.2-4.5, plain BLENDER_EEVEE before that and again from 5.0.
        for name in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
            try:
                scene.render.engine = name
            except Exception:
                continue
            print(f"[RENDER] Using {name} engine")
            break
        else:
            print("[WARN] Could not set EEVEE engine, using default")
    elif engine == "CYCLES":
        scene.render.engine = "CYCLES"
        scene.cycles.samples = 64
        print("[RENDER] Using Cycles engine (64 samples)")

    scene.render.resolution_x = render_cfg.get("resolution_x", 960)
    scene.render.resolution_y = render_cfg.get("resolution_y", 540)
    scene.render.image_settings.file_format = 'PNG'

    setup_colour_management(render_cfg)

    # Enable ambient occlusion if available
    try:
        scene.eevee.use_gtao = True
        scene.eevee.gtao_distance = 1.0
    except AttributeError:
        pass  # Not available in this Blender version

    print(f"[RENDER] Resolution: {scene.render.resolution_x}×{scene.render.resolution_y}")


def setup_colour_management(render_cfg):
    """Choose how scene light becomes pixels, instead of inheriting a default.

    Blender's default view transform is whatever the installed version ships
    — Filmic in 3.x, AgX from 4.0 — and AgX with no "look" is a deliberately
    flat grading base: mid-grey lifted, contrast held back for a colourist to
    add. Nobody grades these frames, so a white-walled plan came out as pale
    grey on pale grey. The walkthrough and the saved .blend now use
    ``render.view_transform`` (default ``Standard``, the same transform the
    evaluation previews already use, and the closest match to what the web
    viewer shows for the same model), with ``render.look`` and
    ``render.exposure`` available for anyone who wants a filmic grade.

    A name this Blender does not have is skipped rather than fatal: the next
    candidate is tried, and the build goes on with what it could set.
    """
    view = bpy.context.scene.view_settings
    requested = str(render_cfg.get("view_transform", "Standard"))
    for transform in (requested, "Standard"):
        try:
            view.view_transform = transform
            break
        except (TypeError, ValueError):
            print(f"[WARN] View transform {transform!r} is not available in this Blender")
    look = str(render_cfg.get("look", "None"))
    # Blender 4+ prefixes looks with their transform ("AgX - High Contrast").
    for candidate in (look, f"{view.view_transform} - {look}", "None"):
        try:
            view.look = candidate
            break
        except (TypeError, ValueError):
            continue
    try:
        view.exposure = float(render_cfg.get("exposure", 0.0))
        view.gamma = 1.0
    except (TypeError, ValueError):
        pass
    print(f"[RENDER] Colour: {view.view_transform}, look {view.look}, "
          f"exposure {view.exposure:+.2f}")


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _ceiling_objects():
    """The objects that close the building from above."""
    return [obj for obj in bpy.data.objects
            if obj.type == 'MESH'
            and (obj.get("archx3d_kind") == "roof" or obj.name.startswith("Ceiling"))]


def render_frames(config=None):
    """Render all animation frames as PNG images.

    The walkthrough camera orbits above the building looking down. With the
    ceilings in place that is a film of a grey lid: no room, door or piece of
    furniture is ever visible. So the ceilings are left out of these frames
    (``render.hide_ceiling``, default true) and the orbit shows the interior.
    Only the render is affected; the GLB and the .blend were already written
    with their ceilings.
    """
    scene = bpy.context.scene
    frames_dir = os.path.join(OUTPUT_DIR, 'frames')
    os.makedirs(frames_dir, exist_ok=True)

    hidden = []
    if (config or {}).get("render", {}).get("hide_ceiling", True):
        for obj in _ceiling_objects():
            if not obj.hide_render:
                obj.hide_render = True
                hidden.append(obj)
        if hidden:
            print(f"[RENDER] {len(hidden)} ceiling object(s) left out of the "
                  "walkthrough so the interior is visible")

    # With the lid off, the established shallow orbit (about 20 degrees above
    # the horizon) still hides every room behind its own walls. Raise and
    # close the camera for these frames so it looks down into the plan.
    camera, target = scene.camera, bpy.data.objects.get("CameraTarget")
    original_location = None
    if hidden and camera is not None and target is not None:
        reach = (target.location.y - camera.location.y) / 1.5  # the plan's larger side
        if reach > 0:
            original_location = camera.location.copy()
            camera.location = (camera.location.x,
                               target.location.y - reach * 1.05,
                               max(camera.location.z, reach * 0.95))

    total = scene.frame_end - scene.frame_start + 1
    print(f"[RENDER] Rendering {total} frames...")

    try:
        for f in range(scene.frame_start, scene.frame_end + 1):
            scene.frame_set(f)
            scene.render.filepath = os.path.join(frames_dir, f'frame_{f:04d}.png')
            bpy.ops.render.render(write_still=True)
            if f % 20 == 0:
                print(f"  Frame {f}/{scene.frame_end}")
    finally:
        for obj in hidden:
            obj.hide_render = False
        if original_location is not None:
            camera.location = original_location

    print(f"[OK] All {total} frames rendered to {frames_dir}")


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def _supported_gltf_options(options):
    """Drop options the running Blender's glTF exporter does not define.

    The exporter's property set changes between releases, and passing an
    unknown keyword raises — which would lose the GLB entirely over an option
    that is a refinement, not a requirement. Same defensive posture the
    materials module takes with renamed Principled sockets.
    """
    try:
        known = set(bpy.ops.export_scene.gltf.get_rna_type().properties.keys())
    except Exception:  # pragma: no cover - depends on Blender internals
        return {"filepath": options["filepath"], "export_format": options["export_format"]}

    kept = {k: v for k, v in options.items() if k in known or k == "filepath"}
    for dropped in sorted(set(options) - set(kept)):
        print(f"[EXPORT] note: this Blender's glTF exporter has no '{dropped}'")
    return kept


@contextlib.contextmanager
def _flattened_materials():
    """Flatten procedural material inputs for export, if the module is present."""
    if not VISION_AVAILABLE or not hasattr(bl_materials, "flattened_for_export"):
        yield 0
        return
    with bl_materials.flattened_for_export() as count:
        yield count


@contextlib.contextmanager
def _quiet_exporter():
    """Keep the glTF exporter's per-mesh progress out of the log.

    It writes two lines for every mesh, three thousand of them for a school, and
    a warning among them is as good as lost. Its own ``export_loglevel`` is not
    usable: setting it raises in the Blender 5.3 exporter. So the messages below
    a warning are dropped where they are logged.
    """
    logger = logging.getLogger("glTFImporter")   # its name for both directions

    def worth_reading(record):
        return record.levelno >= logging.WARNING

    logger.addFilter(worth_reading)
    try:
        yield
    finally:
        logger.removeFilter(worth_reading)


#: A ceiling panel sends all of its light into the room below it; a point
#: light of the same wattage sends half of it up into the ceiling. Doubling
#: the stand-in's power puts the same flux into the room.
AREA_AS_POINT_GAIN = 2.0


@contextlib.contextmanager
def _area_lights_as_points():
    """Export AREA lights as POINT lights, then put them back.

    glTF's KHR_lights_punctual has no area light, so the exporter drops every
    one with "Unsupported light source AREA" — and in a furnished build most
    ceiling fixtures are area lights, which left those rooms unlit in the
    viewer. For the duration of the export each is switched to a point light
    at the same position; the saved .blend and the rendered frames keep the
    real area lights.
    """
    changed = []
    for obj in bpy.data.objects:
        if obj.type != 'LIGHT' or obj.data is None or obj.data.type != 'AREA':
            continue
        data = obj.data
        if any(entry[0] == data.name for entry in changed):
            continue  # shared datablock, already switched
        try:
            energy = data.energy
            data.type = 'POINT'
            # Changing the type re-wraps the datablock; fetch it again.
            bpy.data.lights[data.name].energy = energy * AREA_AS_POINT_GAIN
            changed.append((data.name, energy))
        except Exception as exc:  # noqa: BLE001 - a refinement, never fatal
            print(f"[EXPORT] note: could not stand in for area light {obj.name}: {exc}")
    try:
        yield len(changed)
    finally:
        for name, energy in changed:
            light = bpy.data.lights.get(name)
            if light is None:
                continue
            try:
                light.type = 'AREA'
                bpy.data.lights[name].energy = energy
            except Exception as exc:  # noqa: BLE001
                print(f"[EXPORT] note: could not restore area light {name}: {exc}")


def export_scene(config, graph=None, room_transforms=None, *, building=None, lighting=None):
    """Export the scene in configured formats.

    Before the GLB is written every object is tagged with what it *is* — roof,
    wall, furniture, the room it belongs to — and the scene carries a small
    manifest of its rooms. The web viewer needs that to hide the roof and fly
    to a room; without it, it has to infer both from mesh names and bounding
    boxes. Tagging creates no geometry and changes no material, so a build with
    it and a build without it render identically.

    ``room_transforms`` is passed straight through to the manifest so its room
    bounds describe where each storey was built rather than where it was drawn;
    see ``blender.metadata.scene_manifest``.
    """
    export_cfg = config.get("export", {})
    glb_failed = False

    if VISION_AVAILABLE:
        try:
            counts = bl_metadata.tag_scene(graph, config, room_transforms,
                                           building=building, lighting=lighting)
            print(f"[METADATA] Tagged {bl_metadata.summarise(counts)}")
        except Exception as e:  # noqa: BLE001 - never fail a build over metadata
            print(f"[WARN] Metadata tagging skipped: {e}")

    if export_cfg.get("glb", True):
        try:
            options = _supported_gltf_options({
                "filepath": OUTPUT_GLB_PATH,
                "export_format": "GLB",
                # Carries the archx3d_* custom properties into glTF `extras`.
                # Without this the tagging above would be written and dropped.
                "export_extras": True,
                # Punctual lights via KHR_lights_punctual. Off by default in the
                # exporter, so the reconstructed lighting rig — which is the
                # whole point of the lighting module — never reached the viewer.
                "export_lights": True,
                "export_cameras": True,
                # The one animation is the camera going round at a steady speed,
                # and the exporter samples every object at every frame to find
                # that out. A frame in ten says the same thing: turning at a
                # constant rate is what the player does between two of them.
                "export_frame_step": 10,
            })
            # Procedural Base Color/Roughness cannot survive glTF; substitute the
            # flat values they were built from, export, then restore the graphs.
            with _flattened_materials() as flattened, _area_lights_as_points() as stood_in, \
                    _quiet_exporter():
                if flattened:
                    print(f"[EXPORT] flattened {flattened} procedural input(s) for glTF")
                if stood_in:
                    print(f"[EXPORT] {stood_in} area light(s) exported as point lights "
                          "(glTF has no area light)")
                bpy.ops.export_scene.gltf(**options)
            glb_size = os.path.getsize(OUTPUT_GLB_PATH)
            print(f"[EXPORT] GLB saved: {OUTPUT_GLB_PATH} ({glb_size:,} bytes)")
        except Exception as e:
            # The GLB is the deliverable. Carrying on would end in "Generation
            # Complete!" and exit 0 with no model, so the .blend is still saved
            # below for diagnosis and the build then fails.
            print(f"[ERROR] GLB export failed: {e}")
            glb_failed = True

    if export_cfg.get("blend", True):
        # Sliders to open each door with, for a person working in Blender. Added
        # here so that they cannot reach the GLB, which is already written.
        try:
            controls = blender_build.add_open_controls()
            print(f"[EXPORT] {controls} door and window leaves given an 'open' slider")
        except Exception as e:  # noqa: BLE001 - never lose the file over a slider
            print(f"[WARN] No 'open' sliders on the doors: {e}")
        try:
            bpy.ops.wm.save_as_mainfile(filepath=OUTPUT_BLEND_PATH)
            print(f"[EXPORT] Blend saved: {OUTPUT_BLEND_PATH}")
        except Exception as e:
            print(f"[ERROR] Blend save failed: {e}")

    if glb_failed:
        sys.exit(1)


# ---------------------------------------------------------------------------
# Material Resolution
# ---------------------------------------------------------------------------

def resolve_materials(styling):
    """Build materials from styling.json data, or use defaults.
    
    Returns (wall_material, floor_material, ceiling_material)
    """
    if not styling or not styling.get("rooms"):
        print("[MATERIALS] Using default colors (no styling data)")
        wall_mat = create_material("WallMaterial", DEFAULT_WALL_COLOR, roughness=0.8)
        floor_mat = create_material("FloorMaterial", DEFAULT_FLOOR_COLOR, roughness=0.3)
        ceiling_mat = create_material("CeilingMaterial", DEFAULT_CEILING_COLOR, roughness=0.9)
        return wall_mat, floor_mat, ceiling_mat

    # Use the first room's wall color as the primary wall color
    rooms = styling["rooms"]
    wall_hex = rooms[0].get("wall_color_hex", DEFAULT_WALL_COLOR)
    
    # Determine floor color from floor material description
    floor_mat_name = rooms[0].get("floor_material", "").lower()
    if "oak" in floor_mat_name or "wood" in floor_mat_name:
        floor_hex = "#C19A6B"  # Warm wood
    elif "concrete" in floor_mat_name:
        floor_hex = "#808080"
    elif "tile" in floor_mat_name or "marble" in floor_mat_name:
        floor_hex = "#E8E0D8"
    elif "dark" in floor_mat_name:
        floor_hex = "#4A3728"
    else:
        floor_hex = DEFAULT_FLOOR_COLOR

    style_name = styling.get("overall_style", "Default")
    print(f"[MATERIALS] Style: {style_name} | Walls: {wall_hex} | Floor: {floor_hex}")

    wall_mat = create_material("WallMaterial", wall_hex, roughness=0.8)
    floor_mat = create_material("FloorMaterial", floor_hex, roughness=0.3)
    ceiling_mat = create_material("CeilingMaterial", DEFAULT_CEILING_COLOR, roughness=0.9)

    return wall_mat, floor_mat, ceiling_mat


# ---------------------------------------------------------------------------
# Scene Graph → Materials
# ---------------------------------------------------------------------------

def library_for(graph):
    """Build the material library, configured by the scene's dominant style."""
    style, confidence = _dominant_style(graph)
    library = bl_materials.MaterialLibrary(style=style, style_confidence=confidence)
    print(f"[STYLE] {bl_styles.describe(style)} (confidence {confidence:.2f})")
    return library


def _dominant_style(graph):
    """Area-weighted style across the rooms that have one.

    Mirrors ``vision.appearance.dominant_style`` but reads the persisted graph
    rather than the in-flight room records, so it works on a reloaded scene.
    """
    scores = {}
    for room in graph.rooms:
        if room.style and room.style != "unknown":
            weight = max(room.area, 1.0) * max(room.style_confidence, 0.2)
            scores[room.style] = scores.get(room.style, 0.0) + weight
    if not scores:
        return "unknown", 0.0
    best = max(sorted(scores), key=lambda key: scores[key])
    return best, min(1.0, scores[best] / sum(scores.values()))


def palette_for(graph, room_id):
    """The colour palette of a room, or the largest room's as a fallback.

    Objects that never got a room assignment still deserve a coherent scheme,
    and the primary room's palette is the best available answer.
    """
    room = graph.room_by_id(room_id) if room_id else None
    if room is not None and room.palette is not None:
        return room.palette
    for candidate in sorted(graph.rooms, key=lambda r: -r.area):
        if candidate.palette is not None:
            return candidate.palette
    return None


def resolve_materials_from_graph(graph, library):
    """Wall / floor / ceiling materials from the observed finishes.

    Per-room finishes take precedence; the graph-level ones are the fallback
    for consumers that predate per-room appearance.
    """
    primary = max(graph.rooms, key=lambda r: r.area) if graph.rooms else None
    room_palette = primary.palette if primary is not None else None

    wall_finish = (primary.wall_finish if primary else None) or (
        graph.walls[0].finish if graph.walls else None
    )
    floor_finish = (primary.floor_finish if primary else None) or graph.floor
    ceiling_finish = (primary.ceiling_finish if primary else None) or graph.ceiling

    return (
        library.surface(wall_finish, "wall", room_palette, "WallMaterial"),
        library.surface(floor_finish, "floor", room_palette, "FloorMaterial"),
        library.surface(ceiling_finish, "ceiling", room_palette, "CeilingMaterial"),
    )


def laid_floor(material, family=None):
    """A floor material as the boards or tiles it is made of, for the viewer.

    Falls back to the material itself: a floor of concrete or carpet has no
    pattern worth drawing, and an install without the appearance modules has
    nobody to draw one.
    """
    if not VISION_AVAILABLE or material is None:
        return material
    family = family or material.get("archx3d_family")
    pattern = LAID_AS.get(str(family))
    colour_hex = material.get("archx3d_base_color")
    if pattern is None or not colour_hex:
        return material
    return bl_surfaces.patterned(material, str(colour_hex), pattern)


def finish_materials(graph=None, library=None):
    """Materials for everything the walls, floor and ceiling do not cover.

    ``rooms`` in the result gives a floor for a room's type, and for a room by
    its id where a photograph or the user settled that room's own.
    """
    out = {key: create_material("Finish_" + key if key not in ("glass", "door", "frame")
                                else {"glass": "Glass", "door": "DoorLeaf",
                                      "frame": "OpeningFrame"}[key], *look)
           for key, look in FINISHES.items()}
    rooms, made = {}, {}
    for room_type, (name, colour_hex, roughness, pattern) in ROOM_FLOORS.items():
        if name not in made:
            made[name] = create_material("Finish_" + name, colour_hex, roughness)
            if pattern and VISION_AVAILABLE:
                made[name] = bl_surfaces.patterned(made[name], colour_hex, pattern)
        rooms[room_type] = made[name]
    if VISION_AVAILABLE:
        out["tiles"] = bl_surfaces.patterned(out["tiles"], FINISHES["tiles"][0], "wall_tiles")
        if graph is not None and library is not None:
            for room in graph.rooms:
                if room.floor_finish is not None:
                    rooms[room.id] = laid_floor(
                        library.surface(room.floor_finish, "floor", room.palette))
    out["rooms"] = rooms
    return out


# ---------------------------------------------------------------------------
# Scene Graph → Furniture
# ---------------------------------------------------------------------------

def build_furniture(graph, library, include_uncertain=False):
    """Instantiate every buildable object from the scene graph.

    Objects flagged uncertain are skipped by default: the brief is explicit
    that an omission is preferable to a guess.
    """
    if not VISION_AVAILABLE:
        return []

    buildable = graph.buildable_objects(include_uncertain=include_uncertain)
    skipped = len(graph.objects) - len(buildable)

    built = []
    shared, palettes = {}, {}
    # In the order of their names. Blender keeps its objects sorted and walks the
    # list from the last one added to find a place for the next, so in any other
    # order ten thousand pieces of furniture take as long as the rest of the build.
    for scene_object in sorted(buildable, key=blender_furniture.object_name):
        variant = vision_assets.get_variant(scene_object.asset)
        builder_name = variant.builder if variant else "build_box_furniture"
        params = dict(variant.params) if variant else {}

        # Materials are resolved per object against its own room's palette, so
        # a bedroom's scheme does not leak into the living room.
        room_id = scene_object.room_id
        if room_id not in palettes:
            palettes[room_id] = palette_for(graph, room_id)
        slots = library.for_object(scene_object, palettes[room_id])
        obj = blender_furniture.build_object(
            scene_object, slots, builder_name, params, shared)
        if obj is not None:
            built.append(obj)

    print(f"[FURNITURE] Built {len(built)} objects from {len(shared)} meshes"
          + (f", skipped {skipped} uncertain" if skipped else ""))

    # Report what was withheld so the omission is visible, not silent.
    if skipped:
        withheld = sorted({o.category for o in graph.objects if o not in buildable})
        print(f"[FURNITURE] Withheld (low confidence): {', '.join(withheld)}")

    return built


def build_architecture(graph, library):
    """Build columns, beams, partitions and similar structural elements."""
    if not VISION_AVAILABLE or not graph.architecture:
        return 0

    built = 0
    for element in graph.architecture:
        if element.uncertain:
            continue
        part = blender_furniture.Part()
        part.box_base(
            (0, 0),
            (element.dimensions.width, element.dimensions.depth, element.dimensions.height),
            0.0,
        )
        decision = library.resolve(element.finish.material, "object")
        material = library.get(element.finish.color_hex, decision.material)
        obj = part.to_object(f"arch_{element.id}", [material])
        obj.location = (element.position.x, element.position.y, element.position.z)
        obj.rotation_euler = (0.0, 0.0, math.radians(element.rotation_z))
        built += 1

    if built:
        print(f"[ARCHITECTURE] Built {built} structural elements")
    return built


# ---------------------------------------------------------------------------
# Scene Graph → Lighting
# ---------------------------------------------------------------------------

def load_lighting_settings(config):
    """The resolved lighting setting for this build, or ``None`` if unusable.

    ``data/lighting.json`` (written by main.py) wins over ``config.json``. A
    setting that cannot be honoured is reported and the build continues with
    ``auto`` rather than failing: lighting is appearance, and a model lit by
    the default is more useful than no model.
    """
    try:
        import lighting_config
    except ImportError as exc:  # pragma: no cover - install layout
        print(f"[WARN] lighting_config unavailable ({exc})")
        return None
    path = os.path.join(DATA_DIR, lighting_config.SETTINGS_FILENAME)
    try:
        settings = lighting_config.read(path)
        source = path if settings is not None else "config.json"
        if settings is None:
            settings = lighting_config.from_config(config)
    except (lighting_config.LightingError, ValueError, OSError) as exc:
        print(f"[WARN] Lighting setting not usable ({exc}); using auto")
        settings, source = lighting_config.resolve(None), "default"
    print(f"[LIGHTING] preset '{settings['preset']}' (from {source})")
    return settings


def setup_lighting_from_graph(graph, center_x, center_y, max_dim, config):
    """Build the lighting rig from the graph's environment and luminaires.

    Returns True when the graph supplied something usable; the caller falls
    back to the generic rig when it did not.
    """
    style, _ = _dominant_style(graph)
    report = bl_lighting.build(graph, style=style, config=config)

    for note in report.notes:
        print(f"[LIGHTING] {note}")
    print(f"[LIGHTING] {report.summary()}")

    # A rig with no fixtures *and* no sun lights nothing; anything else is a
    # legitimate scene (a daylit room needs no lamps).
    return report.fixtures > 0 or report.sun


# ---------------------------------------------------------------------------
# Evaluation Previews
# ---------------------------------------------------------------------------

def render_previews(graph, config):
    """Render one deterministic preview per stored viewpoint.

    The whole pipeline lives in ``modules/render``; this is only the hook that
    starts it. It runs in-process because the scene is already built here —
    reloading the .blend we just exported would double the cost for nothing.

    Skipped when ARCHX3D_SKIP_PREVIEW=1, and a no-op when the graph carries no
    viewpoints (no reference photographs were supplied).
    """
    if os.environ.get("ARCHX3D_SKIP_PREVIEW") == "1":
        print("[PREVIEW] Skipped (ARCHX3D_SKIP_PREVIEW=1)")
        return None
    if graph is None or not getattr(graph, "viewpoints", None):
        return None

    try:
        from render import preview as render_preview
    except ImportError as exc:
        print(f"[PREVIEW] Render pipeline unavailable ({exc})")
        return None

    try:
        report = render_preview.render_after_generation(graph, config, base_dir=BASE_DIR)
    except Exception as exc:  # A diagnostic pass must never fail the build.
        print(f"[PREVIEW] Preview pass failed: {exc}")
        return None

    for note in report.notes:
        print(f"[PREVIEW] {note}")
    print(f"[PREVIEW] {report.summary()}")
    print(f"[PREVIEW] Manifest: {report.manifest_path}")
    return report


# ---------------------------------------------------------------------------
# Main Entry Point
# ---------------------------------------------------------------------------

def main():
    # The walkthrough is rendered by a second Blender, which main.py starts on
    # the scene.blend this script saved once the model itself is safely out.
    if os.environ.get("ARCHX3D_RENDER_FRAMES") == "1":
        render_frames(load_config())
        return

    print("=" * 60)
    print("  ArchX3D — Blender 3D Generator")
    print("=" * 60)

    ensure_output_dir()
    clean_scene()

    # Load all data
    config = load_config()
    building = load_building()
    graph = load_scene_graph()
    styling = load_styling() if graph is None else None

    include_uncertain = config.get("include_uncertain_objects", False)
    library = library_for(graph) if (graph is not None and VISION_AVAILABLE) else None

    # Build materials — the scene graph's observed finishes take precedence
    # over the legacy text styling, which takes precedence over defaults.
    if graph is not None and library is not None:
        wall_mat, floor_mat, ceiling_mat = resolve_materials_from_graph(graph, library)
    else:
        wall_mat, floor_mat, ceiling_mat = resolve_materials(styling)

    # Build geometry: a direct extrusion of the validated architectural model
    # — every storey of every building, walls at their own measured
    # thicknesses, floors on the real footprint, openings as actual holes.
    materials = finish_materials(graph, library)
    materials.update(wall=wall_mat, floor=laid_floor(floor_mat), ceiling=ceiling_mat)
    report = blender_build.build(
        building, materials,
        wall_height=config.get("wall_height"),
        generate_floor=config.get("generate_floor", True),
        generate_ceiling=config.get("generate_ceiling", True),
    )
    print("[BUILDING] built %d building(s), %d storey(s)"
          % (report.get("buildings", 1), report.get("levels", 1)))
    x0, y0, x1, y1 = blender_build.bounds(building)
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    max_dim = max(x1 - x0, y1 - y0)

    # Furniture and structure from the vision scene graph. Openings are not
    # taken from it: the drawing's own doors and windows were cut from the
    # model above, and a photograph that suggests another one in a wall the
    # drawing shows as solid is not evidence enough to cut a hole.
    if graph is not None and library is not None:
        if graph.openings:
            print(f"[OPENINGS] {len(graph.openings)} scene-graph opening(s) not cut; "
                  "the architectural model's openings are authoritative")
        build_architecture(graph, library)
        build_furniture(graph, library, include_uncertain=include_uncertain)
        for line in library.log:
            print(f"[MATERIALS] {line}")
        print(f"[MATERIALS] {library.summary()}")

    # Lighting — from the shared lighting model (modules/lighting_config.py):
    # data/lighting.json when main.py was given --lighting or the wizard chose
    # a preset, else config.json's "lighting" block, else "auto" (observed
    # lighting when the scene graph recorded some, otherwise the default
    # preset). The generic 3-point rig remains only as the last resort for an
    # install without the appearance modules.
    lighting_settings = load_lighting_settings(config)
    if VISION_AVAILABLE and lighting_settings is not None:
        style = _dominant_style(graph)[0] if graph is not None else "unknown"
        report = bl_lighting.build_from_settings(
            lighting_settings, building, graph, style=style,
            ceiling_height=config.get("wall_height"))
        for note in report.notes:
            print(f"[LIGHTING] {note}")
        print(f"[LIGHTING] {report.summary()}")
    else:
        print("[LIGHTING] Falling back to the generic 3-point rig")
        setup_lighting(cx, cy, max_dim, config)

    setup_render(config)
    setup_camera_and_animation(cx, cy, max_dim, config, graph)
    apply_storey_transforms(building, graph)

    # Export. The same storey transforms that moved the shell and its contents
    # also move the manifest's room bounds, so the viewer's minimap, walk spawn
    # and room navigation agree with the geometry on a multi-storey model.
    export_scene(config, graph, blender_build.room_transforms(building),
                 building=building, lighting=lighting_settings)

    # Evaluation previews — one deterministic low-resolution image per stored
    # viewpoint, for `vision.similarity` to score. Rendered here, in the
    # process that just built the scene, rather than by reloading the .blend.
    render_previews(graph, config)

    print("=" * 60)
    print("  ArchX3D — Generation Complete!")
    print("=" * 60)


if __name__ == "__main__":
    main()