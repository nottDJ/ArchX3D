"""
ArchX3D — The shared lighting model
===================================
One description of a scene's lighting, used by both halves of the product:
the Blender build (``modules/blender/lighting.py#build_from_settings``) and
the web viewer (``web/lib/viewer/lighting.ts``). The presets live in
``modules/lighting_presets.json``; the viewer ships an identical copy, and a
test fails the build if the two drift.

Why one model
-------------
Before this, the build lit a DXF-only model with a hard-coded "key/fill/rim"
rig whose area light the glTF exporter dropped and whose 2049-lux sun the
viewer passed to three.js unscaled, while the viewer ran its own unrelated
sun at a fixed offset. Nothing a user chose could reach both. Now a preset —
or a custom setting — is resolved once, here, into plain numbers; Blender
builds exactly those; the GLB's manifest records them; and the viewer's
"As built" mode reads them back, so the model looks the same in both places
until the user deliberately changes it.

The shape
---------
::

    {
      "preset": "daylight" | "overcast" | ... | "auto" | "custom",
      "sun":      {"enabled", "azimuth_deg", "elevation_deg", "strength",
                   "temperature_k", "softness"},
      "sky":      {"strength", "temperature_k"},
      "interior": {"enabled", "power_scale", "temperature_k"},
      "viewer":   {"environment", "exposure", "tone_mapping", "ambient"}
    }

Units are Blender's: sun strength in W/m² (about 4 is full daylight), sky as
world-background strength, interior ``power_scale`` as a multiplier on every
luminaire's watts. Azimuth is a compass bearing clockwise from the drawing's
+Y axis to the sun; elevation is degrees above the horizon.

``"auto"`` — the default — keeps what the pipeline did before this module
existed wherever that was sound: a scene graph with a recorded lighting
environment (from reference photographs) lights itself from what was
observed. Otherwise ``auto`` means the ``default_preset``.

Pure Python, no ``bpy``: imported by main.py, the API and inside Blender.
"""

from __future__ import annotations

import copy
import json
import math
import os
import sys
from typing import Any, Dict, Optional, Tuple

def _presets_path() -> str:
    """Where ``lighting_presets.json`` is, from source or a frozen bundle.

    Beside this file in a checkout and inside Blender. In the PyInstaller
    backend this module is archived at the bundle root while the data files
    ship under ``modules/`` (see ``desktop/archx3d-backend.spec``).
    """
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lighting_presets.json")
    bundle = getattr(sys, "_MEIPASS", None)
    if not os.path.exists(here) and bundle:
        return os.path.join(bundle, "modules", "lighting_presets.json")
    return here


PRESETS_PATH = _presets_path()

AUTO = "auto"
CUSTOM = "custom"

#: Where a resolved setting is handed from main.py to the Blender child.
SETTINGS_FILENAME = "lighting.json"

TONE_MAPPINGS = ("aces", "agx", "neutral", "linear")


class LightingError(ValueError):
    """A lighting specification that cannot be honoured, with the reason."""


_cache: Optional[Dict[str, Any]] = None


def load_presets() -> Dict[str, Any]:
    """The shared presets document. Cached; treat as read-only."""
    global _cache
    if _cache is None:
        with open(PRESETS_PATH, "r", encoding="utf-8") as fh:
            _cache = json.load(fh)
    return _cache


def preset_names() -> Tuple[str, ...]:
    return tuple(load_presets()["presets"].keys())


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


def resolve(spec: Any = None) -> Dict[str, Any]:
    """Turn a user's lighting request into complete, clamped settings.

    ``spec`` may be ``None`` (auto), a preset name, or a dict with an optional
    ``"preset"`` and any subset of the ``sun``/``sky``/``interior``/``viewer``
    blocks overriding it. Unknown preset names and malformed values raise
    :class:`LightingError` — a build asked for "golden hour" must not quietly
    be lit at noon.
    """
    presets = load_presets()
    if spec is None or spec == "":
        spec = {"preset": AUTO}
    elif isinstance(spec, str):
        spec = {"preset": spec.strip().lower()}
    elif not isinstance(spec, dict):
        raise LightingError("lighting must be a preset name or an object, not %s"
                            % type(spec).__name__)

    name = str(spec.get("preset") or AUTO).strip().lower().replace(" ", "_").replace("-", "_")
    if name == CUSTOM and spec.get("based_on") in presets["presets"]:
        # A custom setting read back from disk starts where it started before.
        base_name = spec["based_on"]
    elif name in (AUTO, CUSTOM):
        base_name = presets["default_preset"]
    elif name in presets["presets"]:
        base_name = name
    else:
        raise LightingError("unknown lighting preset %r; choose one of: %s"
                            % (name, ", ".join((AUTO,) + preset_names())))

    base = copy.deepcopy(presets["presets"][base_name])
    base.pop("label", None)
    overridden = False
    for block in ("sun", "sky", "interior", "viewer"):
        patch = spec.get(block)
        if patch is None:
            continue
        if not isinstance(patch, dict):
            raise LightingError("lighting.%s must be an object" % block)
        for key, value in patch.items():
            if key not in base[block]:
                raise LightingError("unknown lighting setting %s.%s" % (block, key))
            # Only a value that differs is an override. Resolving settings that
            # were themselves resolved from a preset — as every build does when
            # it reads data/lighting.json back — must still name that preset.
            if base[block][key] != value:
                base[block][key] = value
                overridden = True

    # Any override makes the result a custom setting — it is no longer what
    # the preset's name promises — and `based_on` records where it started.
    if overridden or name == CUSTOM:
        settings = {"preset": CUSTOM, "based_on": base_name, **base}
    else:
        settings = {"preset": name, **base}
    return _clamp(settings)


def _number(block: str, key: str, value: Any, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise LightingError("lighting.%s.%s must be a number, not %r" % (block, key, value))
    return float(min(hi, max(lo, value)))


def _clamp(settings: Dict[str, Any]) -> Dict[str, Any]:
    limits = load_presets()["limits"]
    sun, sky, interior, viewer = (settings[k] for k in ("sun", "sky", "interior", "viewer"))

    sun["enabled"] = bool(sun["enabled"])
    sun["azimuth_deg"] = _number("sun", "azimuth_deg", sun["azimuth_deg"], -1e6, 1e6) % 360.0
    sun["elevation_deg"] = _number("sun", "elevation_deg", sun["elevation_deg"], *limits["elevation_deg"])
    sun["strength"] = _number("sun", "strength", sun["strength"], *limits["sun_strength"])
    sun["temperature_k"] = _number("sun", "temperature_k", sun["temperature_k"], *limits["temperature_k"])
    sun["softness"] = _number("sun", "softness", sun["softness"], *limits["softness"])

    sky["strength"] = _number("sky", "strength", sky["strength"], *limits["sky_strength"])
    sky["temperature_k"] = _number("sky", "temperature_k", sky["temperature_k"], *limits["temperature_k"])

    interior["enabled"] = bool(interior["enabled"])
    interior["power_scale"] = _number("interior", "power_scale", interior["power_scale"], *limits["power_scale"])
    interior["temperature_k"] = _number("interior", "temperature_k", interior["temperature_k"], *limits["temperature_k"])

    viewer["exposure"] = _number("viewer", "exposure", viewer["exposure"], 0.2, 3.0)
    viewer["ambient"] = _number("viewer", "ambient", viewer["ambient"], 0.0, 2.0)
    if viewer["tone_mapping"] not in TONE_MAPPINGS:
        raise LightingError("lighting.viewer.tone_mapping must be one of %s" % ", ".join(TONE_MAPPINGS))
    if not isinstance(viewer["environment"], str) or not viewer["environment"]:
        raise LightingError("lighting.viewer.environment must be a preset name")
    return settings


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------


def sun_vector(azimuth_deg: float, elevation_deg: float) -> Tuple[float, float, float]:
    """Unit vector from the scene *toward* the sun, in plan metres (+Z up).

    Azimuth 0 points along the drawing's +Y, 90 along +X. The viewer applies
    its plan→Y-up conversion ``(x, y, z) -> (x, z, -y)`` to the same vector.
    """
    az = math.radians(azimuth_deg)
    el = math.radians(elevation_deg)
    return (math.sin(az) * math.cos(el), math.cos(az) * math.cos(el), math.sin(el))


def room_lamp_power(area_m2: float, scale: float) -> float:
    """Watts for the ceiling lamp lighting an unfurnished room.

    Grows with the floor it must cover, bounded so a cupboard is not dark and a
    hall is not a floodlit stadium. Tuned to sit at the same brightness as the
    catalogue's own ceiling lights (see ``vision.catalog``) at scale 1.
    """
    return round(min(150.0, max(25.0, 5.0 * max(0.0, area_m2))) * max(0.0, scale), 3)


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def write(settings: Dict[str, Any], path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2)


def read(path: str) -> Optional[Dict[str, Any]]:
    """Resolved settings from ``path``, or ``None`` when there is no file.

    A file that exists but cannot be honoured raises: it was written on
    purpose, and building with something else would contradict it.
    """
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return resolve(json.load(fh))


def from_config(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Settings from ``config.json``'s optional ``"lighting"`` block."""
    return resolve((config or {}).get("lighting"))
