/**
 * ArchX3D — The colour of outside
 * ===============================
 * Three colours — zenith, horizon, ground — for the walk-mode backdrop, derived
 * from the lighting the viewer is already showing. Pure arithmetic with no
 * `three` import, so the rules are tested in Node (see `tests/walk.test.cjs`).
 *
 * The rules, in one place:
 *
 * * **How bright** follows the sky fill. The daylight preset's fill is the
 *   reference for a full day sky; a preset with a tenth of it is night.
 * * **Which blue** follows the sky's colour temperature, pulled toward the
 *   day or night palette rather than used raw: a 6800 K "sky" is a white with
 *   a blue cast, not the blue of a sky.
 * * **A low sun warms the horizon.** Below about 20° the horizon moves toward
 *   amber, which is what makes golden hour read as golden hour through a
 *   window.
 * * **No sun, no warmth.** With the sun off the horizon stays neutral however
 *   the sliders were left.
 */

/** sRGB components, each 0–1. */
export type Rgb = readonly [number, number, number];

export interface SkyInputs {
  readonly sunEnabled: boolean;
  /** Degrees above the horizon. */
  readonly sunElevation: number;
  readonly sunIntensity: number;
  /** The viewer's hemisphere fill; about 0.28 on the daylight preset. */
  readonly skyIntensity: number;
  readonly skyTemperature: number;
}

export interface SkyPalette {
  readonly zenith: Rgb;
  readonly horizon: Rgb;
  readonly ground: Rgb;
  /** 0 at night, 1 in full daylight. Exposed for tests and tuning. */
  readonly daylight: number;
}

/** The sky fill of the daylight preset: what "a full day sky" means here. */
export const DAY_SKY_INTENSITY = 0.28;

const DAY = {
  zenith: [0.36, 0.56, 0.84] as Rgb,
  horizon: [0.82, 0.88, 0.93] as Rgb,
  ground: [0.46, 0.47, 0.44] as Rgb,
};
const NIGHT = {
  zenith: [0.02, 0.03, 0.07] as Rgb,
  horizon: [0.06, 0.08, 0.13] as Rgb,
  ground: [0.035, 0.04, 0.045] as Rgb,
};
const AMBER: Rgb = [0.98, 0.66, 0.38];
/** An overcast sky: the blue goes, the brightness stays. */
const OVERCAST: Rgb = [0.74, 0.77, 0.8];

function clamp01(value: number): number {
  return Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : 0;
}

function mix(a: Rgb, b: Rgb, t: number): Rgb {
  const k = clamp01(t);
  return [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k];
}

export function skyPalette(input: SkyInputs): SkyPalette {
  // Eased, not linear: half the fill still reads as a day sky. Not a square
  // root, though — that left the night preset (a thirteenth of the day fill)
  // with a sky a quarter as bright as noon.
  const daylight = Math.pow(clamp01(input.skyIntensity / DAY_SKY_INTENSITY), 0.75);

  let zenith = mix(NIGHT.zenith, DAY.zenith, daylight);
  let horizon = mix(NIGHT.horizon, DAY.horizon, daylight);
  const ground = mix(NIGHT.ground, DAY.ground, daylight);

  // A cool, high colour temperature with a weak sun is cloud, not clear sky.
  const sunStrength = input.sunEnabled ? clamp01(input.sunIntensity / 1.15) : 0;
  const cloud = clamp01((input.skyTemperature - 7000) / 1500) * (1 - sunStrength) * daylight;
  zenith = mix(zenith, OVERCAST, cloud * 0.8);
  horizon = mix(horizon, OVERCAST, cloud * 0.6);

  // A low sun warms the horizon, and a little of the zenith.
  if (input.sunEnabled && input.sunIntensity > 0) {
    const low = clamp01((20 - input.sunElevation) / 18) * daylight;
    horizon = mix(horizon, AMBER, low * 0.75);
    zenith = mix(zenith, AMBER, low * 0.12);
  }

  return { zenith, horizon, ground, daylight };
}
