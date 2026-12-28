"""
ArchX3D — Lighting reconstruction
=================================
Turns the scene graph's :class:`~vision.schema.LightingEnvironment` and its
recovered luminaires into a physically plausible Blender lighting rig.

Three contributions, built in order
-----------------------------------
1. **Sun** — a directional light aimed through the room's actual glazing,
   using the plan heading and elevation the vision layer recorded. Skipped
   entirely when ``daylight_direction`` is ``-1``: the pipeline is saying it
   does not know where the windows face, and inventing a sun in an arbitrary
   direction would put hard shadows across the room in a direction nothing
   supports.
2. **Sky** — a world background whose colour and strength come from the
   environment's ambient level and colour temperature. This is what fills the
   shadows; without it interiors render with black corners regardless of how
   many lamps are placed.
3. **Fixtures** — the observed luminaires, each with its catalog photometry,
   scaled by the style's gain.

Why not just place lamps
------------------------
Interior lighting is dominated by what bounces, not by what emits. A room lit
only by the lamps that happen to be visible in a photograph renders far darker
and harder than the photograph, because the photograph also contains daylight
through a window, light from the next room, and inter-reflection the fixture
list never mentions. The environment terms are what stand in for all of that.

Units
-----
Blender's point and area lights are in watts, which is what the catalog's
photometry already uses, so fixture power passes through directly. Sun
strength is in W/m² — a different quantity entirely — and is derived from the
environment rather than from any fixture.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

import bpy

from vision import catalog

from . import colour, styles

#: Sun irradiance at full daylight, W/m². Blender's sun strength is not a
#: photometric watt; ~4 reads as bright daylight in EEVEE and Cycles alike.
FULL_DAYLIGHT = 4.2

#: Ambient world strength at each time of day, before the environment's own
#: ambient level scales it.
SKY_STRENGTH = {
    "day": 0.85,
    "overcast": 1.05,   # the sky *is* the light source when overcast
    "evening": 0.35,
    "night": 0.12,
}

#: Sky colour temperature. Overcast sky is markedly cooler than direct sun;
#: night is dominated by whatever spills from interior fixtures.
SKY_CCT = {
    "day": 6800.0,
    "overcast": 7600.0,
    "evening": 4200.0,
    "night": 5200.0,
}

#: Sun colour temperature. Low sun is heavily reddened by atmosphere.
SUN_CCT = {
    "day": 5600.0,
    "overcast": 6400.0,
    "evening": 3100.0,
    "night": 4000.0,
}

#: Angular diameter of the sun disc in degrees, before softening. The real sun
#: is 0.53°; larger values are how a soft-shadow overcast look is produced.
SUN_ANGLE_SHARP = 0.53
SUN_ANGLE_DIFFUSE = 11.0

#: World-background strength per unit of a setting's ``sky.strength``.
#:
#: The shared lighting model states the sky as the fill the web viewer applies:
#: a hemisphere light, from above only, at ``sky_per_blender`` (0.35) of the
#: value. Used as Blender's world strength unconverted, the same number is a
#: sphere of light from every direction — the ground included, since the model
#: has no terrain to shade it — and at "daylight" (sky 0.8, sun 3.0 W/m2) it
#: delivered as much light as the sun did. Nothing cast a readable shadow and
#: every surface came out the same pale grey: the washed-out walkthrough.
#:
#: 0.4 puts the daylight preset near the 4:1 direct-to-diffuse ratio the viewer
#: already shows for the same setting, so the two renderers agree on what a
#: preset looks like. The setting itself — and what the GLB manifest records —
#: is unchanged.
WORLD_PER_SKY = 0.4


@dataclass
class LightingReport:
    """What was actually built, for the run log."""

    fixtures: int = 0
    sun: bool = False
    sky_strength: float = 0.0
    sun_strength: float = 0.0
    time_of_day: str = "day"
    notes: List[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"{self.fixtures} fixture(s)"]
        if self.sun:
            parts.append(f"sun {self.sun_strength:.2f} W/m2")
        else:
            # Why there is none is in `notes`: an observed environment with no
            # recorded window heading, or a setting that turned the sun off.
            parts.append("no sun")
        parts.append(f"sky {self.sky_strength:.2f}")
        return f"{self.time_of_day}: " + ", ".join(parts)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def build(graph, style: str = "unknown", config: Optional[Dict] = None) -> LightingReport:
    """Build the full rig from the graph's lighting environments.

    Returns a report; the caller decides whether to fall back to a generic rig
    when nothing usable was found.
    """
    config = config or {}
    environment = _dominant_environment(graph)
    report = LightingReport(time_of_day=environment.time_of_day if environment else "day")

    _, gain, softness_bias = styles.lighting_bias(style)

    if environment is not None:
        report.sky_strength = _build_world(environment, softness_bias)
        sun_strength = _build_sun(environment, graph, softness_bias)
        report.sun = sun_strength > 0.0
        report.sun_strength = sun_strength
        if not report.sun:
            report.notes.append(
                "no daylight direction recorded; sky-only ambient"
            )
    else:
        report.sky_strength = _build_default_world()
        report.notes.append("no lighting environment in the graph; neutral sky")

    report.fixtures = _build_fixtures(graph, style, gain, environment)
    return report


def _dominant_environment(graph):
    """The lighting environment of the largest room that has one.

    One environment for the scene rather than one per room: sun direction and
    time of day are properties of the *building*, and a walkthrough that
    changed the time of day between rooms would look broken. Per-room variation
    lives in the fixtures, which are placed per room.
    """
    candidates = [
        room for room in getattr(graph, "rooms", [])
        if getattr(room, "lighting", None) is not None
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda room: room.area).lighting


# ---------------------------------------------------------------------------
# World
# ---------------------------------------------------------------------------


def _build_world(environment, softness_bias: float) -> float:
    """Sky dome: fills shadow, sets overall exposure and colour cast."""
    world = bpy.data.worlds.new("ArchX3D_Sky")
    bpy.context.scene.world = world
    world.use_nodes = True

    background = world.node_tree.nodes["Background"]
    base = SKY_STRENGTH.get(environment.time_of_day, 0.7)

    # The environment's ambient level is a relative brightness, so it scales
    # the time-of-day baseline rather than replacing it.
    strength = base * (0.45 + environment.ambient)

    # A room with lots of glazing gets more of its light from the sky.
    strength *= 1.0 + 0.5 * environment.window_contribution

    kelvin = SKY_CCT.get(environment.time_of_day, 6500.0)
    red, green, blue = colour.kelvin_to_rgb(kelvin)

    background.inputs[0].default_value = (red, green, blue, 1.0)
    background.inputs[1].default_value = round(strength, 4)
    return strength


def _build_default_world() -> float:
    """Neutral sky for a graph with no environment recorded."""
    world = bpy.data.worlds.new("ArchX3D_Sky")
    bpy.context.scene.world = world
    world.use_nodes = True
    background = world.node_tree.nodes["Background"]
    background.inputs[0].default_value = (0.62, 0.66, 0.72, 1.0)
    background.inputs[1].default_value = 0.45
    return 0.45


# ---------------------------------------------------------------------------
# Sun
# ---------------------------------------------------------------------------


def _build_sun(environment, graph, softness_bias: float) -> float:
    """Directional daylight, aimed through the recorded glazing.

    Returns the strength used, or 0.0 when no sun was built.
    """
    if environment.daylight_direction < 0:
        return 0.0
    if environment.time_of_day == "night":
        return 0.0

    strength = (
        FULL_DAYLIGHT
        * max(0.05, environment.window_contribution)
        * (0.4 + 0.6 * environment.ambient)
    )
    if environment.time_of_day == "overcast":
        strength *= 0.35   # the disc is gone; the sky carries the light
    elif environment.time_of_day == "evening":
        strength *= 0.45

    bpy.ops.object.light_add(type="SUN", location=(0.0, 0.0, 10.0))
    sun = bpy.context.object
    sun.name = "Sun_Daylight"
    data = sun.data

    data.energy = round(strength, 4)
    data.color = colour.kelvin_to_rgb(SUN_CCT.get(environment.time_of_day, 5600.0))

    # Softness maps to the sun's angular diameter, which is the physically
    # correct control: a bigger apparent disc gives a wider penumbra.
    softness = min(1.0, max(0.0, environment.shadow_softness + softness_bias))
    data.angle = math.radians(
        SUN_ANGLE_SHARP + (SUN_ANGLE_DIFFUSE - SUN_ANGLE_SHARP) * softness
    )

    sun.rotation_euler = _sun_rotation(
        environment.daylight_direction, environment.daylight_elevation
    )
    sun["archx3d_direction"] = environment.daylight_direction
    sun["archx3d_elevation"] = environment.daylight_elevation
    return strength


def _sun_rotation(direction_deg: float, elevation_deg: float):
    """Euler angles aiming a sun *from* a plan heading at a given elevation.

    ``daylight_direction`` is where the light comes *from* — the heading of the
    window in plan, measured from the room centre. A Blender sun points along
    its local -Z, so it is tilted down from vertical by the sun's zenith angle
    and then spun to face the right way round.
    """
    elevation = max(1.0, min(89.0, elevation_deg))
    zenith = math.radians(90.0 - elevation)

    # Rotating about X tips the -Z axis toward +Y; the Z rotation then swings
    # that tilt to the requested plan heading. Adding 180 makes the light
    # travel *from* the heading rather than toward it.
    return (zenith, 0.0, math.radians(direction_deg + 180.0))


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _build_fixtures(graph, style: str, gain: float, environment) -> int:
    """Recreate the observed luminaires as Blender lights."""
    lights = graph.buildable_lights() if hasattr(graph, "buildable_lights") else []
    if not lights:
        return 0

    # Lamps carry the room after dark and are largely invisible at noon, so
    # their contribution is scaled by how much daylight the room is getting.
    daylight_damping = 1.0
    if environment is not None and environment.time_of_day == "day":
        daylight_damping = 1.0 - 0.45 * environment.window_contribution

    created = 0
    shared: Dict[tuple, object] = {}
    # By name, for the reason blender_generator.build_furniture gives.
    for source in sorted(lights, key=lambda source: str(source.id)):
        prior = catalog.get_light_prior(source.kind)

        # Not bpy.ops, for the reason given in _build_room_lamps: with sixty
        # rooms this one loop was three quarters of the whole build.
        name = f"Light_{source.id}"
        energy = max(0.0, source.power_w) * gain * daylight_damping
        like = (prior.blender_type, energy, source.color_temperature_k, source.size,
                source.length)
        light_object = bpy.data.objects.new(
            name, shared.get(like) or bpy.data.lights.new(name, prior.blender_type))
        light_object.location = (source.position.x, source.position.y, source.position.z)
        bpy.context.collection.objects.link(light_object)
        if prior.blender_type == "SPOT":
            light_object.rotation_euler = (math.pi, 0.0, 0.0)  # aimed at the floor
        light_object["archx3d_id"] = source.id
        light_object["archx3d_kind"] = source.kind
        light_object["archx3d_confidence"] = round(source.confidence, 3)
        created += 1
        if like in shared:
            continue
        # One lamp's settings for all that are alike: a block of flats has the
        # same ceiling light a hundred times over, and glTF can say so.
        shared[like] = data = light_object.data

        data.energy = energy
        data.color = colour.kelvin_to_rgb(source.color_temperature_k)

        if prior.blender_type == "AREA":
            data.size = max(0.02, source.size)
            if source.length > 0:
                data.shape = "RECTANGLE"
                data.size_y = max(0.02, source.length)
        elif prior.blender_type == "SPOT":
            data.spot_size = math.radians(70.0)
            data.spot_blend = 0.35
            data.shadow_soft_size = max(0.01, source.size / 2.0)
        else:
            data.shadow_soft_size = max(0.01, source.size / 2.0)

    return created


# ---------------------------------------------------------------------------
# From the shared lighting model
# ---------------------------------------------------------------------------


def build_from_settings(settings: Dict, building: Optional[Dict] = None, graph=None,
                        style: str = "unknown",
                        ceiling_height: Optional[float] = None) -> LightingReport:
    """Build the rig a resolved ``lighting_config`` setting describes.

    ``settings`` comes from ``lighting_config.resolve`` — every number is
    already validated and clamped, so nothing here second-guesses it.

    ``"auto"`` with a scene graph that recorded a lighting environment keeps
    the observed rig exactly as :func:`build` makes it: those lights were
    measured from the user's photographs, and a preset would overrule
    evidence. Every other case — a named preset, a custom setting, or a model
    with nothing observed — is built from the settings:

    * **Sky** — world background, strength and colour temperature.
    * **Sun** — a SUN light from the azimuth/elevation, its disc widened by
      ``softness``. Exported to glTF as a directional light.
    * **Interior** — the scene graph's luminaires, scaled by ``power_scale``,
      plus one ceiling lamp per enclosed room that has none, so an unfurnished
      DXF-only model is lit inside rather than a black box. POINT lights only:
      the glTF exporter drops AREA lights, and a lamp the viewer never
      receives is a lamp the user never sees.
    """
    if settings.get("preset") == "auto" and graph is not None \
            and _dominant_environment(graph) is not None:
        report = build(graph, style=style)
        report.notes.append("lighting: auto, from the observed environment")
        if report.fixtures > 0 or report.sun:
            return report
        # Observed but empty: fall through and light it from the preset. The
        # world `build` created is replaced below.

    sun_cfg, sky_cfg, interior = settings["sun"], settings["sky"], settings["interior"]
    report = LightingReport(time_of_day=settings.get("based_on") or settings.get("preset", "custom"))
    report.notes.append("lighting: %s" % settings.get("preset"))

    # -- sky -------------------------------------------------------------
    world = bpy.data.worlds.new("ArchX3D_Sky")
    bpy.context.scene.world = world
    world.use_nodes = True
    background = world.node_tree.nodes["Background"]
    red, green, blue = colour.kelvin_to_rgb(sky_cfg["temperature_k"])
    background.inputs[0].default_value = (red, green, blue, 1.0)
    background.inputs[1].default_value = round(sky_cfg["strength"] * WORLD_PER_SKY, 4)
    report.sky_strength = sky_cfg["strength"]

    # -- sun -------------------------------------------------------------
    if sun_cfg["enabled"] and sun_cfg["strength"] > 0.0:
        from mathutils import Vector
        from lighting_config import sun_vector

        toward = Vector(sun_vector(sun_cfg["azimuth_deg"], sun_cfg["elevation_deg"]))
        bpy.ops.object.light_add(type="SUN", location=tuple(toward * 20.0))
        sun = bpy.context.object
        sun.name = "Sun_Daylight"
        sun.data.energy = round(sun_cfg["strength"], 4)
        sun.data.color = colour.kelvin_to_rgb(sun_cfg["temperature_k"])
        sun.data.angle = math.radians(
            SUN_ANGLE_SHARP + (SUN_ANGLE_DIFFUSE - SUN_ANGLE_SHARP) * sun_cfg["softness"])
        # A SUN shines along its local -Z; aim that axis from the sun to the scene.
        sun.rotation_euler = (-toward).to_track_quat("-Z", "Y").to_euler()
        sun["archx3d_role"] = "sun"
        sun["archx3d_azimuth"] = sun_cfg["azimuth_deg"]
        sun["archx3d_elevation"] = sun_cfg["elevation_deg"]
        report.sun = True
        report.sun_strength = sun_cfg["strength"]
    else:
        report.notes.append("sun off")

    # -- interior --------------------------------------------------------
    if interior["enabled"] and interior["power_scale"] > 0.0:
        lit_rooms = set()
        if graph is not None:
            _, gain, _ = styles.lighting_bias(style)
            report.fixtures += _build_fixtures(
                graph, style, gain * interior["power_scale"], None)
            lit_rooms = {lt.room_id for lt in graph.buildable_lights() if lt.room_id} \
                if hasattr(graph, "buildable_lights") else set()
        report.fixtures += _build_room_lamps(building, lit_rooms, interior, ceiling_height)
    else:
        report.notes.append("interior lights off")
    return report


def _build_room_lamps(building: Optional[Dict], lit_rooms, interior: Dict,
                      ceiling_height: Optional[float]) -> int:
    """One ceiling lamp per enclosed room that has no luminaire of its own.

    Placed where the room was *drawn* and tagged with its room id, exactly
    like furniture, so ``blender_generator.apply_storey_transforms`` lifts an
    upper storey's lamps onto the storey with everything else in the room.
    """
    if not building:
        return 0
    import blender_build
    from lighting_config import room_lamp_power

    rgb = colour.kelvin_to_rgb(interior["temperature_k"])
    created = 0
    shared: Dict[float, object] = {}
    for _b, level in blender_build.iter_levels(building):
        height = float(blender_build.storey_height(level, ceiling_height)
                       or level.get("height") or 2.7)
        for room in level.get("rooms", []):
            if room.get("is_exterior") or room.get("id") in lit_rooms:
                continue
            centroid = room.get("centroid")
            if not centroid:
                poly = room.get("polygon") or []
                if not poly:
                    continue
                centroid = (sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly))
            power = room_lamp_power(float(room.get("area", 0.0)), interior["power_scale"])
            if power <= 0.0:
                continue
            # Not bpy.ops: an operator re-evaluates the whole scene each time,
            # and two hundred lamps in a building of six hundred doors spent
            # longer on that than on everything else put together.
            name = "RoomLight_%s" % room.get("id", created)
            power = round(power, 1)
            fresh = power not in shared
            if fresh:
                shared[power] = bpy.data.lights.new(name, "POINT")
            lamp = bpy.data.objects.new(name, shared[power])
            lamp.location = (float(centroid[0]), float(centroid[1]), max(1.8, height - 0.35))
            bpy.context.collection.objects.link(lamp)
            if fresh:
                lamp.data.energy = power
                lamp.data.color = rgb
                lamp.data.shadow_soft_size = 0.15
            lamp["archx3d_room"] = room.get("id", "")
            lamp["archx3d_role"] = "room_lamp"
            created += 1
    return created


# ---------------------------------------------------------------------------
# Fallback
# ---------------------------------------------------------------------------


def build_fallback_rig(center_x: float, center_y: float, max_dim: float,
                       wall_height: float = 3.0) -> LightingReport:
    """Generic three-point rig, for a graph with no lighting at all.

    Retained because an unfurnished architectural shell built straight from a
    DXF has no luminaires and no environment, and must still be visible.
    """
    report = LightingReport(time_of_day="day", notes=["generic three-point rig"])

    bpy.ops.object.light_add(type="SUN", location=(center_x, center_y, wall_height * 4))
    key = bpy.context.object
    key.name = "Key_Sun"
    key.data.energy = 3.0
    key.data.angle = math.radians(4.0)
    key.rotation_euler = (math.radians(50.0), 0.0, math.radians(35.0))

    bpy.ops.object.light_add(
        type="AREA", location=(center_x - max_dim, center_y - max_dim, wall_height * 2)
    )
    fill = bpy.context.object
    fill.name = "Fill_Area"
    fill.data.energy = max(60.0, max_dim * 40.0)
    fill.data.size = max(2.0, max_dim * 0.5)

    report.sky_strength = _build_default_world()
    report.sun = True
    report.sun_strength = 3.0
    report.fixtures = 2
    return report
