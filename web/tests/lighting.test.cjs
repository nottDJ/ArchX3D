/**
 * Tests for the viewer's lighting model (`lib/viewer/lighting.ts`) and the
 * lighting fields of the settings store and manifest parser.
 *
 * Pure functions only — the parts that decide what the user sees: which way
 * the sun points, how bright a preset is in the viewer's units, what "As
 * built" means for a new and an old model, which lamps are lit, and that bad
 * stored values cannot break the renderer.
 *
 * Run with `npm test`.
 */

const assert = require("node:assert/strict");
const { describe, it, beforeEach } = require("node:test");

const lighting = require("../.test-build/viewer/lib/viewer/lighting.js");
const settingsModule = require("../.test-build/viewer/lib/viewer/settings.js");
const { parseManifest, parseLighting } = require("../.test-build/viewer/lib/viewer/manifest.js");
const presets = require("../.test-build/viewer/lib/viewer/lightingPresets.json");

const close = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) < eps, `${a} ≉ ${b}`);

/** A build's resolved lighting, as lighting_config.resolve writes it. */
function built(name, overrides = {}) {
  const block = presets.presets[name];
  return {
    preset: name,
    sun: { ...block.sun },
    sky: { ...block.sky },
    interior: { ...block.interior, ...overrides },
    viewer: { ...block.viewer },
  };
}

describe("sun direction", () => {
  it("follows lighting_config.sun_vector through the plan→viewer conversion", () => {
    // Plan (x, y, z-up) → viewer (x, z, -y). Bearing 0 is the drawing's +Y.
    let [x, y, z] = lighting.sunDirection(0, 0);
    close(x, 0);
    close(y, 0);
    close(z, -1);
    [x, y, z] = lighting.sunDirection(90, 0);
    close(x, 1);
    close(z, 0);
    [x, y, z] = lighting.sunDirection(200, 90);
    close(y, 1);
  });

  it("is a unit vector and inverts exactly", () => {
    for (const [az, el] of [[0, 10], [45, 30], [135, 50], [250, 12], [359, 89]]) {
      const d = lighting.sunDirection(az, el);
      close(Math.hypot(...d), 1);
      const back = lighting.directionToAngles(d);
      close(back.azimuth, az, 0.06);
      close(back.elevation, el, 0.06);
    }
  });

  it("keeps a light found below the horizon above it", () => {
    assert.equal(lighting.directionToAngles([0, -1, 0]).elevation, 1);
  });
});

describe("kelvinToRgb", () => {
  it("matches the Python approximation's shape: warm is red, cool is blue, peak 1", () => {
    const warm = lighting.kelvinToRgb(2700);
    const cool = lighting.kelvinToRgb(9000);
    assert.equal(Math.max(...warm), 1);
    assert.equal(Math.max(...cool), 1);
    assert.ok(warm[0] > warm[2]);
    assert.ok(cool[2] > cool[0]);
    // modules/blender/colour.py#kelvin_to_rgb(6500) ≈ (1.0, 0.957, 0.935)
    const d65 = lighting.kelvinToRgb(6500);
    close(d65[0], 1, 1e-9);
    assert.ok(d65[1] > 0.9 && d65[2] > 0.85);
  });

  it("clamps absurd temperatures instead of producing NaN", () => {
    for (const k of [-5, 0, 1e9, Number.POSITIVE_INFINITY]) {
      assert.ok(lighting.kelvinToRgb(k).every(Number.isFinite));
    }
  });
});

describe("presets in viewer units", () => {
  it("lists the shared presets with labels", () => {
    const ids = lighting.NAMED_PRESETS.map((p) => p.id);
    assert.deepEqual(ids, Object.keys(presets.presets));
    assert.equal(lighting.presetLabel("model"), "As built");
    assert.equal(lighting.presetLabel("golden_hour"), "Golden hour");
  });

  it("maps the old generic rig's 3.0 W/m² sun to the viewer's historical 1.15", () => {
    close(3.0 * lighting.SUN_PER_BLENDER, 1.149, 1e-3);
    const daylight = lighting.presetSettings("daylight", null);
    close(daylight.sunIntensity, 1.149, 1e-3);
    assert.equal(daylight.lightingPreset, "daylight");
  });

  it("turns the sun off for night and uses the night environment", () => {
    const night = lighting.presetSettings("night", null);
    assert.equal(night.sunEnabled, false);
    assert.equal(night.environment, "night");
    assert.equal(night.interiorLights, true);
  });

  it("scales lamps relative to the power the model was built with", () => {
    // Built with daylight (0.5): choosing daylight again must not dim them twice.
    assert.equal(lighting.presetSettings("daylight", built("daylight")).interiorIntensity, 1);
    // Night asks for 1.2 of the source power; the lamps are already at 0.5.
    close(lighting.presetSettings("night", built("daylight")).interiorIntensity, 2.4);
    // An older model's lamps were exported at full power.
    close(lighting.presetSettings("night", null).interiorIntensity, 1.2);
    // A build with its lamps off exported none; nothing to be relative to.
    close(lighting.presetSettings("night", built("studio")).interiorIntensity, 1.2);
  });
});

describe("As built", () => {
  it("reproduces the manifest's lighting with lamps at 1×", () => {
    const s = lighting.modelSettings(built("golden_hour"), null);
    assert.equal(s.lightingPreset, "model");
    assert.equal(s.sunAzimuth, 250);
    assert.equal(s.interiorIntensity, 1);
    assert.equal(s.environment, "sunset");
  });

  it("uses an older file's directional light, converted from lux", () => {
    // Every generic-rig build exported a 3.0 W/m² sun as 2049 lux.
    const direction = lighting.sunDirection(40, 30);
    const s = lighting.modelSettings(null, { direction, lux: 2049 });
    close(s.sunIntensity, 1.149, 1e-3);
    close(s.sunAzimuth, 40, 0.06);
    close(s.sunElevation, 30, 0.06);
  });

  it("falls back to the viewer's pre-controls lighting", () => {
    const s = lighting.modelSettings(null, null);
    assert.equal(s.sunIntensity, 1.15);
    assert.equal(s.skyIntensity, 0);
    assert.equal(s.environment, undefined, "an old model must not change the user's environment");
  });

  it("marks any hand edit as custom", () => {
    assert.deepEqual(lighting.lightingEdit({ sunElevation: 20 }), {
      sunElevation: 20,
      lightingPreset: "custom",
    });
  });
});

describe("lamp budget", () => {
  const points = [[0, 0, 0], [10, 0, 0], [1, 0, 0], [5, 0, 0], [2, 0, 0]];

  it("picks the nearest, nearest first", () => {
    assert.deepEqual(lighting.nearestIndices(points, [0, 0, 0], 3), [0, 2, 4]);
    assert.deepEqual(lighting.nearestIndices(points, [9, 0, 0], 2), [1, 3]);
  });

  it("copes with fewer lamps than slots, and with none", () => {
    assert.deepEqual(lighting.nearestIndices(points, [0, 0, 0], 12).length, 5);
    assert.deepEqual(lighting.nearestIndices([], [0, 0, 0], 12), []);
    assert.deepEqual(lighting.nearestIndices(points, [0, 0, 0], 0), []);
  });

  it("is deterministic for equidistant lamps", () => {
    assert.deepEqual(lighting.nearestIndices([[1, 0, 0], [-1, 0, 0]], [0, 0, 0], 1), [0]);
  });
});

describe("lighting settings persistence", () => {
  beforeEach(() => settingsModule.__resetStoreForTests());

  it("defaults to following the model, with the legacy look", () => {
    const d = settingsModule.DEFAULT_SETTINGS;
    assert.equal(d.lightingPreset, "model");
    assert.equal(d.sunIntensity, 1.15);
    assert.equal(d.toneMapping, "aces");
    assert.equal(d.headlight, false);
  });

  it("an older stored settings object gains the lighting defaults", () => {
    const parsed = settingsModule.parseSettings({ walkSpeed: 3, exposure: 1.4 });
    assert.equal(parsed.lightingPreset, "model");
    assert.equal(parsed.exposure, 1.4);
    assert.equal(parsed.sunAzimuth, 129.3);
  });

  it("rejects or clamps hostile values", () => {
    const parsed = settingsModule.parseSettings({
      lightingPreset: "disco",
      toneMapping: "sepia",
      sunIntensity: 1e9,
      sunElevation: -40,
      interiorIntensity: Number.NaN,
      interiorTemperature: 99999,
      sunEnabled: "yes",
    });
    assert.equal(parsed.lightingPreset, "model");
    assert.equal(parsed.toneMapping, "aces");
    assert.equal(parsed.sunIntensity, 5);
    assert.equal(parsed.sunElevation, 1);
    assert.equal(parsed.interiorIntensity, settingsModule.DEFAULT_SETTINGS.interiorIntensity);
    assert.equal(parsed.interiorTemperature, 8000);
    assert.equal(parsed.sunEnabled, true);
  });

  it("a preset applied through the store survives validation intact", () => {
    for (const { id } of lighting.NAMED_PRESETS) {
      const patch = lighting.presetSettings(id, null);
      const next = settingsModule.setSettings(patch);
      for (const [key, value] of Object.entries(patch)) {
        assert.equal(next[key], value, `${id}.${key}`);
      }
    }
  });
});

describe("manifest lighting", () => {
  it("parses a 1.2 manifest's lighting block", () => {
    const block = built("evening");
    const manifest = parseManifest({ archx3d: JSON.stringify({ version: "1.2", rooms: [], lighting: block }) });
    assert.deepEqual(manifest.lighting.sun, block.sun);
    assert.equal(manifest.lighting.viewer.environment, "dawn");
  });

  it("an older manifest has no lighting", () => {
    assert.equal(parseManifest({ archx3d: JSON.stringify({ version: "1.1", rooms: [] }) }).lighting, null);
    assert.equal(parseManifest(undefined).lighting, null);
  });

  it("a damaged block is treated as absent, not half-applied", () => {
    const block = built("night");
    assert.equal(parseLighting({ ...block, sun: { ...block.sun, strength: "lots" } }), null);
    assert.equal(parseLighting({ ...block, interior: null }), null);
    assert.equal(parseLighting("night"), null);
    assert.notEqual(parseLighting(block), null);
  });
});
