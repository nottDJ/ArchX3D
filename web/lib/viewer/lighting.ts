/**
 * ArchX3D — Viewer lighting model
 * ===============================
 * The viewer's half of the shared lighting model. The Blender build lights the
 * scene from `modules/lighting_config.py`; this file turns the same presets —
 * `lightingPresets.json`, a byte-for-byte copy of
 * `modules/lighting_presets.json` that a Python test holds identical — into
 * the viewer's settings, and does the few pieces of arithmetic both sides
 * must agree on.
 *
 * Pure: no three.js, no React. `components/viewer/Lighting.tsx` and
 * `LightRig.tsx` apply what this decides.
 *
 * Units
 * -----
 * The presets are in Blender units (sun W/m², sky world strength). The
 * viewer's rig is calibrated differently — its sun was a fixed 1.15 against
 * ACES at exposure 1 — so a preset's numbers pass through `viewer_units`:
 * a 3.0 W/m² sun, the old generic rig's key light, lands on exactly 1.15.
 *
 * Lamps are different again: `lights.ts` has already put each GLB lamp in
 * viewer units at the power it was *built* with. The build scaled its lamps
 * by its own `interior.power_scale`, so a preset chosen here is applied
 * *relative* to that, or choosing the preset the model was built with would
 * dim or brighten its lamps a second time.
 */

import presetsJson from "./lightingPresets.json";
import type {
  EnvironmentPreset,
  LightingPresetId,
  ManifestLighting,
  ToneMappingMode,
  ViewerSettings,
} from "../../types/viewer";
import { ENVIRONMENT_PRESETS, TONE_MAPPINGS } from "../../types/viewer";

// ---------------------------------------------------------------------------
// The shared presets
// ---------------------------------------------------------------------------

type PresetBlock = Omit<ManifestLighting, "preset" | "based_on"> & { readonly label: string };

interface PresetsDocument {
  readonly default_preset: string;
  readonly viewer_units: { readonly sun_per_blender: number; readonly sky_per_blender: number };
  readonly presets: Readonly<Record<string, PresetBlock>>;
}

const PRESETS = presetsJson as unknown as PresetsDocument;

/** Blender sun W/m² → viewer directional intensity. */
export const SUN_PER_BLENDER = PRESETS.viewer_units.sun_per_blender;
/** Blender world strength → viewer hemisphere intensity. */
export const SKY_PER_BLENDER = PRESETS.viewer_units.sky_per_blender;
/** glTF directional lights are in lux; Blender exports W/m² × 683. */
export const LUX_PER_BLENDER_SUN = 683;

/** The named presets, in the order the panel shows them. */
export type NamedPreset = Exclude<LightingPresetId, "model" | "custom">;

export const NAMED_PRESETS: ReadonlyArray<{ readonly id: NamedPreset; readonly label: string }> =
  Object.entries(PRESETS.presets).map(([id, block]) => ({
    id: id as NamedPreset,
    label: block.label,
  }));

export function presetLabel(id: LightingPresetId): string {
  if (id === "model") return "As built";
  if (id === "custom") return "Custom";
  return PRESETS.presets[id]?.label ?? id;
}

// ---------------------------------------------------------------------------
// The lighting part of the settings
// ---------------------------------------------------------------------------

/** Every settings key the lighting controls own. Editing any of them makes the lighting "custom". */
export const LIGHTING_KEYS = [
  "sunEnabled",
  "sunAzimuth",
  "sunElevation",
  "sunIntensity",
  "sunTemperature",
  "skyIntensity",
  "skyTemperature",
  "interiorLights",
  "interiorIntensity",
  "interiorTint",
  "interiorTemperature",
  "toneMapping",
  "headlight",
  "environment",
  "exposure",
  "ambientIntensity",
] as const satisfies ReadonlyArray<keyof ViewerSettings>;

export type LightingKey = (typeof LIGHTING_KEYS)[number];
export type LightingValues = Pick<ViewerSettings, LightingKey>;

/**
 * The viewer's lighting before it had controls, reproduced exactly.
 *
 * Its sun sat at `centre + radius × (1.1, 1.3, 0.9)` in Y-up space: bearing
 * atan2(1.1, 0.9) ≈ 129.3° from the drawing's +Y, elevation
 * atan(1.3 / √(1.1² + 0.9²)) ≈ 42.5°, white, intensity 1.15, with no sky
 * fill. A GLB that carries no lighting of its own still opens looking the way
 * it always did.
 */
export const LEGACY_LIGHTING: Omit<LightingValues, "environment" | "exposure" | "ambientIntensity" | "toneMapping" | "headlight"> = {
  sunEnabled: true,
  sunAzimuth: 129.3,
  sunElevation: 42.5,
  sunIntensity: 1.15,
  sunTemperature: 6500,
  skyIntensity: 0,
  skyTemperature: 6800,
  interiorLights: true,
  interiorIntensity: 1,
  interiorTint: false,
  interiorTemperature: 3000,
};

function environmentOf(name: string): EnvironmentPreset | undefined {
  return (ENVIRONMENT_PRESETS as readonly string[]).includes(name)
    ? (name as EnvironmentPreset)
    : undefined;
}

function toneMappingOf(name: string): ToneMappingMode {
  return (TONE_MAPPINGS as readonly string[]).includes(name) ? (name as ToneMappingMode) : "aces";
}

/** A preset block (or a build's resolved lighting) in viewer units. */
function toViewer(
  block: Omit<ManifestLighting, "preset" | "based_on">,
  interiorIntensity: number,
): Partial<LightingValues> {
  const environment = environmentOf(block.viewer.environment);
  return {
    sunEnabled: block.sun.enabled && block.sun.strength > 0,
    sunAzimuth: block.sun.azimuth_deg,
    sunElevation: block.sun.elevation_deg,
    sunIntensity: round(block.sun.strength * SUN_PER_BLENDER),
    sunTemperature: block.sun.temperature_k,
    skyIntensity: round(block.sky.strength * SKY_PER_BLENDER),
    skyTemperature: block.sky.temperature_k,
    interiorLights: block.interior.enabled,
    interiorIntensity: round(interiorIntensity),
    interiorTint: false,
    interiorTemperature: block.interior.temperature_k,
    toneMapping: toneMappingOf(block.viewer.tone_mapping),
    exposure: block.viewer.exposure,
    ambientIntensity: block.viewer.ambient,
    ...(environment ? { environment } : {}),
  };
}

/**
 * The settings a named preset sets, relative to how the model was built.
 *
 * `built` is the manifest's lighting, or `null` for an older GLB — whose
 * lamps were exported at full power, which is the same as a build scale of 1.
 */
export function presetSettings(
  id: NamedPreset,
  built: ManifestLighting | null,
): Partial<ViewerSettings> {
  const block = PRESETS.presets[id];
  if (!block) return {};
  const builtScale = built && built.interior.enabled ? built.interior.power_scale : 1;
  const relative = builtScale > 0 ? block.interior.power_scale / builtScale : block.interior.power_scale;
  return { ...toViewer(block, relative), lightingPreset: id };
}

/**
 * What "As built" means for the model in hand.
 *
 * * Manifest 1.2+: exactly the lighting the build used. Lamps at 1× — they
 *   are already at the power the build gave them.
 * * An older GLB with a directional light: that sun's direction and strength.
 *   Before the viewer rescaled directional lights, a generic-rig build's
 *   2049-lux key light arrived in three.js at 2049 and washed the scene out;
 *   converted, it is 3.0 W/m² × 0.383 = 1.15, the viewer's own calibration.
 * * Anything else: the legacy viewer lighting.
 */
export function modelSettings(
  built: ManifestLighting | null,
  fileSun: { readonly direction: readonly [number, number, number]; readonly lux: number } | null,
): Partial<ViewerSettings> {
  if (built) return { ...toViewer(built, 1), lightingPreset: "model" };
  if (fileSun) {
    const { azimuth, elevation } = directionToAngles(fileSun.direction);
    return {
      ...LEGACY_LIGHTING,
      sunAzimuth: azimuth,
      sunElevation: elevation,
      sunIntensity: round((fileSun.lux / LUX_PER_BLENDER_SUN) * SUN_PER_BLENDER),
      lightingPreset: "model",
    };
  }
  return { ...LEGACY_LIGHTING, lightingPreset: "model" };
}

/** A lighting edit: the change, plus the fact that it is no longer a preset. */
export function lightingEdit(patch: Partial<LightingValues>): Partial<ViewerSettings> {
  return { ...patch, lightingPreset: "custom" };
}

// ---------------------------------------------------------------------------
// Geometry and colour
// ---------------------------------------------------------------------------

/**
 * Unit vector from the scene toward the sun, in the viewer's Y-up frame.
 *
 * `lighting_config.sun_vector` gives it in plan metres (x, y, z-up); the one
 * plan→viewer conversion (`lib/viewer/bounds.ts#planToViewer`) is
 * `(x, y, z) → (x, z, -y)`.
 */
export function sunDirection(azimuthDeg: number, elevationDeg: number): [number, number, number] {
  const az = (azimuthDeg * Math.PI) / 180;
  const el = (Math.max(0, Math.min(90, elevationDeg)) * Math.PI) / 180;
  return [Math.sin(az) * Math.cos(el), Math.sin(el), -Math.cos(az) * Math.cos(el)];
}

/** The inverse of `sunDirection`, for a light found in a file. */
export function directionToAngles(direction: readonly [number, number, number]): {
  azimuth: number;
  elevation: number;
} {
  const [x, y, z] = direction;
  const length = Math.hypot(x, y, z) || 1;
  const elevation = (Math.asin(Math.max(-1, Math.min(1, y / length))) * 180) / Math.PI;
  let azimuth = (Math.atan2(x, -z) * 180) / Math.PI;
  if (azimuth < 0) azimuth += 360;
  return { azimuth: round(azimuth, 1), elevation: round(Math.max(1, elevation), 1) };
}

/**
 * Linear RGB of a blackbody, brightest channel 1 — the same approximation
 * as `modules/blender/colour.py#kelvin_to_rgb`, so a 2800 K lamp is the same
 * colour in the viewer as in the render.
 */
export function kelvinToRgb(kelvin: number): [number, number, number] {
  const t = Math.min(12000, Math.max(1000, kelvin)) / 100;
  let red: number;
  let green: number;
  let blue: number;
  if (t <= 66) {
    red = 255;
    green = 99.4708025861 * Math.log(t) - 161.1195681661;
  } else {
    red = 329.698727446 * Math.pow(t - 60, -0.1332047592);
    green = 288.1221695283 * Math.pow(t - 60, -0.0755148492);
  }
  if (t >= 66) blue = 255;
  else if (t <= 19) blue = 0;
  else blue = 138.5177312231 * Math.log(t - 10) - 305.0447927307;

  const channels = [red, green, blue].map((v) => Math.min(255, Math.max(0, v)) / 255);
  const peak = Math.max(...channels) || 1;
  return channels.map((c) => srgbToLinear(c / peak)) as [number, number, number];
}

function srgbToLinear(value: number): number {
  return value <= 0.04045 ? value / 12.92 : Math.pow((value + 0.055) / 1.055, 2.4);
}

// ---------------------------------------------------------------------------
// The lamp budget
// ---------------------------------------------------------------------------

/**
 * Indices of the `count` points nearest `origin`, nearest first.
 *
 * A 250-room model exports 250 lamps. three.js compiles every visible light
 * into every material's shader, and far below that many the fragment shader
 * runs out of uniforms and fails to compile — a black model. So the viewer
 * renders a fixed number of lamps, the ones nearest the camera, re-chosen as
 * it moves; see `LightRig.tsx`.
 */
export function nearestIndices(
  points: ReadonlyArray<readonly [number, number, number]>,
  origin: readonly [number, number, number],
  count: number,
): number[] {
  const scored = points.map((p, index) => ({
    index,
    distance: (p[0] - origin[0]) ** 2 + (p[1] - origin[1]) ** 2 + (p[2] - origin[2]) ** 2,
  }));
  scored.sort((a, b) => a.distance - b.distance || a.index - b.index);
  return scored.slice(0, Math.max(0, count)).map((entry) => entry.index);
}

function round(value: number, digits = 3): number {
  const scale = 10 ** digits;
  return Math.round(value * scale) / scale;
}
