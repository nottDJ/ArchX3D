/**
 * ArchX3D — Punctual light units
 * ==============================
 * Converts the model's own lights from the units the file carries into the
 * units the viewer's lighting rig is calibrated in.
 *
 * The mismatch
 * ------------
 * glTF's `KHR_lights_punctual` defines point and spot intensity in candela, and
 * Blender's exporter honours that: a luminaire's watts become
 * `W × 683 / 4π` cd, so an 18 W table lamp arrives as 978 cd and a 35 W floor
 * lamp as 1902 cd. three.js reads those numbers physically.
 *
 * Nothing else in the scene is physical. The viewer's sun is 1.15, its ambient
 * fill a fraction of one, its exposure about one (see `Lighting.tsx`). Against
 * that scale a lamp two metres from a wall lit it roughly two hundred times
 * harder than daylight did, and ACES clipped every interior to flat white. Walk
 * mode, which is always indoors, showed nothing at all.
 *
 * The scale
 * ---------
 * Dividing by `683 / 4π` undoes the exporter's conversion, so a lamp's intensity
 * in the viewer is its power in watts. That is not a physical claim; it is the
 * value measured to fit the rest of the rig. On four generated models in the
 * desktop app (single-storey, two-storey, a duplex, a 253-room clinic), with the
 * camera held still and only these lights rescaled:
 *
 *     scale        white-clipped share of the walk view
 *     as filed     37–93 %
 *     ÷ 683/4π     within 1 point of the same view with every lamp off
 *     ÷ 683        likewise, but the lamps add under 3 grey levels — unlit
 *
 * So this is the brightest scale at which the lamps still add no clipping of
 * their own.
 *
 * Directional lights are left alone here. glTF gives them in lux, and the
 * generator *does* export one — every build's sun, at strength × 683 (a
 * 3.0 W/m² sun arrives as 2049). Passed to three.js as-is that washed the
 * whole scene out, so `LightRig.tsx` takes every file light off the render
 * layer and the viewer's own sun (`Lighting.tsx`) stands in for it, aimed and
 * scaled from the manifest's lighting or, for an older file, from this light
 * (`lighting.ts#modelSettings`).
 */

import type * as THREE from "three";

/**
 * The brightest a typical lamp may be, in viewer units, and how much of its
 * colour is taken out.
 *
 * The scale above was measured with table and floor lamps. A ceiling light
 * leaves the build at 45 W and every room has two, so a furnished flat came in
 * several times too bright and clipped to flat peach. An eye, or a camera's
 * exposure, adapts to the room it is in; the viewer has one fixed exposure, so
 * the lamps are brought to it instead. White balance is the same story: 3000 K
 * looks white to someone standing under it, and orange on a screen.
 */
export const TYPICAL_LAMP_LIMIT = 14;
export const LAMP_WHITE_BALANCE = 0.65;

/**
 * What to multiply every lamp by so the typical one is within the limit.
 *
 * `builtScale` is the power the build itself scaled its lamps by. The limit is
 * for a lamp at full power, so a model built for daylight keeps its lamps
 * dimmer than the same model built for night.
 */
export function lampExposure(intensities: readonly number[], builtScale = 1): number {
  const sorted = [...intensities].filter((value) => value > 0).sort((a, b) => a - b);
  if (sorted.length === 0) return 1;
  // Upper quartile: the ceiling lights that do the lighting, not the many
  // small lamps around them, and not one odd bright fixture either.
  const typical = sorted[Math.floor((sorted.length - 1) * 0.75)];
  return Math.min(1, (TYPICAL_LAMP_LIMIT * (builtScale > 0 ? builtScale : 1)) / typical);
}

/** glTF candela per unit of viewer light intensity: the exporter's W→cd factor. */
export const CANDELA_PER_VIEWER_UNIT = 683 / (4 * Math.PI);

/**
 * Each light's intensity as the file gave it.
 *
 * Kept aside rather than recomputed so converting is idempotent: the same scene
 * can pass through here twice without its lamps dimming again. A `WeakMap`
 * rather than `userData`, which glTF populates from `extras` and the classifier
 * reads.
 */
const fileIntensity = new WeakMap<THREE.Object3D, number>();

/**
 * Rescale every point and spot light under `root` to viewer units.
 *
 * Returns how many lights were converted.
 */
export function toViewerLightUnits(root: THREE.Object3D): number {
  let converted = 0;
  root.traverse((object) => {
    const light = object as THREE.PointLight | THREE.SpotLight;
    if (!(light as THREE.PointLight).isPointLight && !(light as THREE.SpotLight).isSpotLight) return;

    let candela = fileIntensity.get(light);
    if (candela === undefined) {
      candela = light.intensity;
      fileIntensity.set(light, candela);
    }
    light.intensity = candela / CANDELA_PER_VIEWER_UNIT;
    converted += 1;
  });
  return converted;
}
