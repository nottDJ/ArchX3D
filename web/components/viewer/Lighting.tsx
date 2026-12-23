"use client";

/**
 * ArchX3D — Viewer lighting
 * =========================
 * Image-based lighting, tone mapping and shadows for the loaded model.
 *
 * The relationship with the generator's lighting
 * ---------------------------------------------
 * The Blender scene already carries a lighting rig recovered from the reference
 * photographs — luminaires with real power and colour temperature, a daylight
 * direction, an ambient level. Those lights are exported in the GLB via
 * `KHR_lights_punctual` and three.js instantiates them, so the model arrives
 * already lit the way the reconstruction intended.
 *
 * What this component adds is what a punctual light cannot give: an environment
 * to reflect. Without an environment map every metal reads as flat grey and
 * every gloss surface as matte, because there is nothing in the world for them
 * to mirror. The HDRI here is therefore a *reflection* source first and a fill
 * light second, which is why its intensity is modest by default — turning it up
 * would wash out the lighting the pipeline worked to recover.
 *
 * Tone mapping
 * ------------
 * ACES Filmic, matching what Blender's Filmic/AgX view transform does to the
 * renders the evaluation engine scores. A viewer using linear tone mapping
 * shows visibly different colour from the preview images, and users reasonably
 * conclude one of them is wrong.
 *
 * Shadows
 * -------
 * One shadow-casting directional light, not several. Shadow maps are the single
 * most expensive thing a WebGL scene can do, and a building has large flat
 * surfaces where a second map buys almost nothing and costs a full extra pass.
 *
 * User control
 * ------------
 * Every term here is a setting (`lib/viewer/lighting.ts`): the sun's bearing,
 * height, strength and colour temperature, a hemisphere sky fill, the HDRI,
 * exposure and the tone-mapping operator. The model's own lamps are
 * `LightRig`'s. Lights stay mounted when switched off — at intensity 0 —
 * because adding or removing a light recompiles every material's shader, a
 * visible hitch on a slider drag.
 */

import { Environment } from "@react-three/drei";
import { useThree } from "@react-three/fiber";
import { Component, Suspense, useEffect, useMemo, type ReactNode } from "react";
import * as THREE from "three";

import type { Box } from "@/lib/viewer/bounds";
import { boxCenter, boxRadius } from "@/lib/viewer/bounds";
import { environmentUrl } from "@/lib/viewer/environment";
import { kelvinToRgb, sunDirection } from "@/lib/viewer/lighting";
import type { EnvironmentPreset, ToneMappingMode, ViewerSettings } from "@/types/viewer";

const TONE_MAPPING: Record<ToneMappingMode, THREE.ToneMapping> = {
  aces: THREE.ACESFilmicToneMapping,
  agx: THREE.AgXToneMapping,
  neutral: THREE.NeutralToneMapping,
  linear: THREE.LinearToneMapping,
};

/**
 * How far along its normal a surface is pushed before the shadow test, in
 * metres, for a shadow camera `extent` wide (half-width) on a `mapSize` map.
 *
 * It has to be a few shadow texels, and a texel's size in the world depends
 * on both of those. A fixed 2 cm was a little over one texel on a small flat
 * at 2048 and under half a texel on a large building at 1024 — where every
 * wall the sun grazed self-shadowed in moiré bands. Bounded above so a very
 * large model does not visibly detach its shadows from the walls casting them.
 */
export function shadowNormalBias(extent: number, mapSize: number): number {
  const texel = (2 * extent) / Math.max(256, mapSize);
  return Math.min(0.12, Math.max(0.02, texel * 2.5));
}

/** What the ground bounces back into a hemisphere fill: a warm, dark grey. */
const GROUND_BOUNCE = new THREE.Color(0.18, 0.16, 0.14);

function kelvinColor(kelvin: number): THREE.Color {
  const [r, g, b] = kelvinToRgb(kelvin);
  return new THREE.Color().setRGB(r, g, b);
}

/**
 * Contains a failure of something the scene can do without.
 *
 * The environment map is reflections and a little fill; the building is the
 * point. An HDRI that cannot be read must cost the reflections, not the whole
 * viewer route — which is what an uncaught loader error inside the canvas did.
 */
class Optional extends Component<{ readonly what: string; readonly children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: unknown) {
    console.warn(`[viewer] ${this.props.what} unavailable; continuing without it`, error);
  }

  render() {
    return this.state.failed ? null : this.props.children;
  }
}

export type LightingSettings = Pick<
  ViewerSettings,
  | "sunEnabled"
  | "sunAzimuth"
  | "sunElevation"
  | "sunIntensity"
  | "sunTemperature"
  | "skyIntensity"
  | "skyTemperature"
  | "toneMapping"
>;

export interface LightingProps {
  readonly bounds: Box | null;
  readonly preset: EnvironmentPreset;
  readonly exposure: number;
  readonly ambientIntensity: number;
  readonly lighting: LightingSettings;
  readonly shadows: boolean;
  /**
   * Square shadow map resolution. Lower on a heavy scene: the depth pass costs
   * one full draw of every object, and 2048 squared is four megapixels of it.
   */
  readonly shadowMapSize?: number;
}

export function Lighting({
  bounds,
  preset,
  exposure,
  ambientIntensity,
  lighting,
  shadows,
  shadowMapSize = 2048,
}: LightingProps) {
  const gl = useThree((state) => state.gl);
  const scene = useThree((state) => state.scene);

  // Tone mapping and exposure live on the renderer, not on a material, so they
  // are set imperatively rather than declared. Changing the operator changes
  // every material's shader, so the materials are told.
  useEffect(() => {
    const mapping = TONE_MAPPING[lighting.toneMapping] ?? THREE.ACESFilmicToneMapping;
    if (gl.toneMapping !== mapping) {
      gl.toneMapping = mapping;
      scene.traverse((object) => {
        const materials = (object as THREE.Mesh).material;
        if (!materials) return;
        for (const material of Array.isArray(materials) ? materials : [materials]) {
          material.needsUpdate = true;
        }
      });
    }
    gl.toneMappingExposure = exposure;
  }, [gl, scene, exposure, lighting.toneMapping]);

  const sunColor = useMemo(() => kelvinColor(lighting.sunTemperature), [lighting.sunTemperature]);
  const skyColor = useMemo(() => kelvinColor(lighting.skyTemperature), [lighting.skyTemperature]);

  /**
   * Scale the sun to the building.
   *
   * A shadow camera sized for a 6 m flat will not cover a 60 m office, and one
   * sized for the office wastes almost all of its resolution on a flat — the
   * shadows go soft and blocky. Deriving the frustum from the model's radius
   * keeps texel density roughly constant whatever the building.
   */
  const sun = useMemo(() => {
    const [dx, dy, dz] = sunDirection(lighting.sunAzimuth, lighting.sunElevation);
    if (!bounds) {
      return {
        position: [dx * 25, dy * 25, dz * 25] as const,
        extent: 20,
        far: 80,
        bias: -0.0005,
        normalBias: shadowNormalBias(20, shadowMapSize),
      };
    }

    const centre = boxCenter(bounds);
    const radius = Math.max(2, boxRadius(bounds));
    // Far enough out that the shadow camera's near plane clears the roof
    // whatever the elevation; the frustum below is sized to the model.
    const reach = radius * 1.9;

    return {
      position: [centre[0] + dx * reach, centre[1] + dy * reach, centre[2] + dz * reach] as const,
      extent: radius * 1.35,
      far: radius * 6,
      // Bias scales with the scene: a value tuned for a small model produces
      // shadow acne on a large one, and peter-panning on a smaller one.
      bias: -Math.max(0.00005, radius * 0.00004),
      normalBias: shadowNormalBias(radius * 1.35, shadowMapSize),
    };
  }, [bounds, lighting.sunAzimuth, lighting.sunElevation, shadowMapSize]);

  /**
   * The sun's aim point, as a real scene object.
   *
   * `DirectionalLight.target` defaults to an `Object3D` at the world origin,
   * which points the light at the corner of any building that does not happen
   * to sit there. It must be an object *in the scene* — parenting it to the
   * light instead would make its position relative to the light, so the aim
   * would drift with the sun rather than staying on the model.
   */
  const target = useMemo(() => {
    const centre = bounds ? boxCenter(bounds) : ([0, 0, 0] as const);
    const object = new THREE.Object3D();
    object.position.set(centre[0], centre[1], centre[2]);
    return object;
  }, [bounds]);

  return (
    <>
      {/*
        `background={false}` keeps the HDRI as reflections only. Showing it
        would put a photographic sky behind an architectural model, which reads
        as a render of a render.

        Loaded from the app's own files, never a CDN (see
        lib/viewer/environment.ts), and behind its own Suspense and boundary so
        neither a slow read nor a failed one holds back the model. The `key`
        resets the boundary when the preset changes, so choosing another
        environment retries.
      */}
      <Optional key={preset} what={`environment "${preset}"`}>
        <Suspense fallback={null}>
          <Environment
            files={environmentUrl(preset)}
            background={false}
            environmentIntensity={ambientIntensity}
          />
        </Suspense>
      </Optional>

      {/* A little omnidirectional fill so interiors are never pitch black when
          the model carries no luminaires — a DXF-only build has none. */}
      <ambientLight intensity={ambientIntensity * 0.4} />

      {/* Sky fill: light from above in the sky's colour, bounce from below. */}
      {/* Props, not `args`: changing `args` re-creates the light, and a new
          light recompiles every shader on every slider step. */}
      <hemisphereLight color={skyColor} groundColor={GROUND_BOUNCE} intensity={lighting.skyIntensity} />

      <primitive object={target} />

      <directionalLight
        position={sun.position}
        target={target}
        intensity={lighting.sunEnabled ? lighting.sunIntensity : 0}
        color={sunColor}
        castShadow={shadows && lighting.sunEnabled}
        shadow-mapSize-width={shadowMapSize}
        shadow-mapSize-height={shadowMapSize}
        shadow-camera-near={0.5}
        shadow-camera-far={sun.far}
        shadow-camera-left={-sun.extent}
        shadow-camera-right={sun.extent}
        shadow-camera-top={sun.extent}
        shadow-camera-bottom={-sun.extent}
        shadow-bias={sun.bias}
        shadow-normalBias={sun.normalBias}
      />
    </>
  );
}
