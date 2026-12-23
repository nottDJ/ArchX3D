"""
The shared lighting model: one description, used by Blender and the viewer.

Holds the contract both halves rely on — presets resolve to complete, clamped
numbers; a resolved setting read back is the same setting; a request that
cannot be honoured is refused rather than silently replaced; the viewer's copy
of the presets is the Python one; and the GLB manifest carries both the
lighting and, for a build with no scene graph, the rooms (issue B2).
"""

import json
import math
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "modules"))

import lighting_config as lc  # noqa: E402
from blender import metadata  # noqa: E402

BLOCKS = ("sun", "sky", "interior", "viewer")


def test_every_preset_resolves_completely():
    for name in lc.preset_names():
        settings = lc.resolve(name)
        assert settings["preset"] == name
        assert all(block in settings for block in BLOCKS)
        assert "label" not in settings
        assert 1.0 <= settings["sun"]["elevation_deg"] <= 90.0
        assert settings["viewer"]["tone_mapping"] in lc.TONE_MAPPINGS


def test_auto_and_empty_mean_the_default_preset():
    default = lc.load_presets()["default_preset"]
    for spec in (None, "", "auto", {"preset": "auto"}):
        settings = lc.resolve(spec)
        assert settings["preset"] == "auto"
        assert settings["sun"] == lc.resolve(default)["sun"]


def test_names_are_forgiving_about_case_and_separators():
    assert lc.resolve("Golden Hour")["preset"] == "golden_hour"
    assert lc.resolve("golden-hour")["preset"] == "golden_hour"


def test_unknown_preset_is_refused_with_the_choices():
    with pytest.raises(lc.LightingError, match="daylight"):
        lc.resolve("disco")


@pytest.mark.parametrize("spec, message", [
    ({"sun": {"strength": "bright"}}, "number"),
    ({"sun": {"strength": float("nan")}}, "number"),
    ({"sun": {"colour": 3}}, "unknown lighting setting"),
    ({"viewer": {"tone_mapping": "sepia"}}, "tone_mapping"),
    ({"sky": 4}, "object"),
    (42, "preset name or an object"),
])
def test_malformed_settings_are_refused(spec, message):
    with pytest.raises(lc.LightingError, match=message):
        lc.resolve(spec)


def test_out_of_range_values_are_clamped():
    settings = lc.resolve({"preset": "night", "interior": {"power_scale": 99},
                           "sun": {"elevation_deg": -30, "azimuth_deg": 725}})
    assert settings["interior"]["power_scale"] == 5.0
    assert settings["sun"]["elevation_deg"] == 1.0
    assert settings["sun"]["azimuth_deg"] == pytest.approx(5.0)


def test_an_override_makes_a_custom_setting_that_remembers_its_origin():
    settings = lc.resolve({"preset": "evening", "interior": {"power_scale": 2.0}})
    assert settings["preset"] == "custom"
    assert settings["based_on"] == "evening"
    assert settings["sun"] == lc.resolve("evening")["sun"]


def test_a_resolved_setting_reads_back_unchanged(tmp_path):
    """Regression: every build re-reads data/lighting.json, and a preset read
    back used to come out as 'custom' because each field counted as an
    override."""
    for spec in ("night", {"preset": "overcast", "sky": {"strength": 2.0}}):
        first = lc.resolve(spec)
        path = str(tmp_path / "lighting.json")
        lc.write(first, path)
        assert lc.read(path) == first


def test_read_returns_none_without_a_file(tmp_path):
    assert lc.read(str(tmp_path / "nope.json")) is None


def test_from_config():
    assert lc.from_config({})["preset"] == "auto"
    assert lc.from_config({"lighting": "studio"})["preset"] == "studio"
    assert lc.from_config({"lighting": {"preset": "night"}})["preset"] == "night"


def test_sun_vector_convention():
    """Azimuth is a compass bearing from the drawing's +Y; elevation above
    the horizon. The viewer relies on exactly this."""
    x, y, z = lc.sun_vector(0, 0)
    assert (round(x, 6), round(y, 6), round(z, 6)) == (0, 1, 0)
    x, y, z = lc.sun_vector(90, 0)
    assert (round(x, 6), round(y, 6), round(z, 6)) == (1, 0, 0)
    x, y, z = lc.sun_vector(123, 90)
    assert round(z, 6) == 1
    assert math.isclose(sum(c * c for c in lc.sun_vector(211, 37)), 1.0)


def test_room_lamp_power_is_bounded_and_scaled():
    assert lc.room_lamp_power(1.0, 1.0) == 25.0
    assert lc.room_lamp_power(10.0, 1.0) == 50.0
    assert lc.room_lamp_power(500.0, 1.0) == 150.0
    assert lc.room_lamp_power(10.0, 0.5) == 25.0
    assert lc.room_lamp_power(10.0, 0.0) == 0.0


def test_the_viewer_ships_the_same_presets():
    """The web viewer cannot import Python, so it carries a copy. A copy that
    drifts would make 'As built' in the viewer disagree with the build."""
    web_copy = os.path.join(ROOT, "web", "lib", "viewer", "lightingPresets.json")
    with open(web_copy, encoding="utf-8") as fh:
        assert json.load(fh) == lc.load_presets(), (
            "web/lib/viewer/lightingPresets.json differs from "
            "modules/lighting_presets.json; copy the latter over the former")


def test_presets_name_only_environments_the_viewer_ships():
    hdri = os.listdir(os.path.join(ROOT, "web", "public", "hdri"))
    with open(os.path.join(ROOT, "web", "lib", "viewer", "environment.ts"), encoding="utf-8") as fh:
        source = fh.read()
    for name in lc.preset_names():
        env = lc.resolve(name)["viewer"]["environment"]
        assert f"{env}:" in source, env
    assert len(hdri) >= 10


# --- the GLB manifest --------------------------------------------------------


def _building():
    square = [[0, 0], [4, 0], [4, 3], [0, 3]]
    upper = [[10, 0], [14, 0], [14, 3], [10, 3]]
    return {
        "buildings": [{"id": "b1", "levels": [
            {"id": "l0", "height": 2.7, "elevation": 0.0, "placement": [0, 0],
             "rooms": [{"id": "r1", "polygon": square, "area": 12.0, "label": "KITCHEN",
                        "room_type": "kitchen", "neighbour_ids": ["r2"]},
                       {"id": "bad", "polygon": [[0, 0], [1, 1]], "area": 0.0}]},
            {"id": "l1", "height": 2.7, "elevation": 3.0, "placement": [-10, 0],
             "rooms": [{"id": "r2", "polygon": upper, "area": 12.0, "room_type": "unknown"}]},
        ]}],
    }


def test_manifest_lists_rooms_without_a_scene_graph():
    building = _building()
    import blender_build
    manifest = metadata.scene_manifest(
        None, {}, blender_build.room_transforms(building), building=building)
    rooms = {r["id"]: r for r in manifest["rooms"]}
    assert set(rooms) == {"r1", "r2"}, "the degenerate room must be skipped"
    assert rooms["r1"]["name"] == "KITCHEN"
    assert rooms["r1"]["connected_to"] == ["r2"]
    assert rooms["r1"]["bounds_max"] == [4, 3]
    # The upper storey is reported where it was built, not where it was drawn.
    assert rooms["r2"]["bounds_min"] == [0, 0]
    assert rooms["r2"]["elevation"] == 3.0
    assert rooms["r2"]["name"] == "Room"


def test_manifest_carries_the_lighting_and_version():
    settings = lc.resolve("night")
    manifest = metadata.scene_manifest(None, {}, {}, lighting=settings)
    assert manifest["version"] == "1.2"
    assert manifest["lighting"] == settings


def test_manifest_without_building_or_graph_is_still_valid():
    manifest = metadata.scene_manifest()
    assert manifest["rooms"] == [] and "lighting" not in manifest
