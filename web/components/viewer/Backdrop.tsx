"use client";

/**
 * ArchX3D — What is outside the building, in walk mode
 * ====================================================
 * A sky above and ground below, so that a window, an open door or the gap a
 * drawing leaves in a wall shows *outside* rather than nothing.
 *
 * Why it exists
 * -------------
 * The viewer's canvas is transparent over the app's dark surface, with a faint
 * grid for a site. From an orbit that reads as a model on a drafting table and
 * is exactly right. From inside, at eye height, it is a daylit room whose
 * windows look onto a black void — and the first thing a person does in walk
 * mode is look out of a window.
 *
 * Why not the HDRI
 * ----------------
 * The environment map is used for reflections only (see `Lighting.tsx`): a
 * photograph of somebody else's street behind this building reads as a render
 * of a render, and claims a setting the drawing never gave. This is a gradient
 * derived from the lighting the user chose — the sky's own colour and
 * strength, the sun's height — so "Night" is dark outside, "Golden hour" is
 * warm at the horizon, and nothing is depicted that was not specified.
 *
 * Cost
 * ----
 * One sphere and one disc, two draw calls, no textures. The dome follows the
 * camera so it can never be walked out of or clipped by the far plane, and
 * writes no depth, so it is always behind everything.
 */

import { useFrame } from "@react-three/fiber";
import { useMemo, useRef } from "react";
import * as THREE from "three";

import type { Box } from "@/lib/viewer/bounds";
import { skyPalette, type SkyInputs } from "@/lib/viewer/sky";

const VERTEX = /* glsl */ `
  varying vec3 vDirection;
  void main() {
    vDirection = normalize(position);
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const FRAGMENT = /* glsl */ `
  uniform vec3 uZenith;
  uniform vec3 uHorizon;
  uniform vec3 uGround;
  varying vec3 vDirection;
  void main() {
    float h = normalize(vDirection).y;
    // Above the horizon: horizon haze rising quickly into the zenith colour.
    vec3 sky = mix(uHorizon, uZenith, pow(clamp(h, 0.0, 1.0), 0.55));
    // Below it: the ground's colour, meeting the haze in a soft band.
    vec3 colour = mix(uGround, sky, smoothstep(-0.04, 0.02, h));
    gl_FragColor = vec4(colour, 1.0);
    #include <colorspace_fragment>
  }
`;

export interface BackdropProps {
  readonly bounds: Box | null;
  readonly lighting: SkyInputs;
  /** Whether the ground should take the sun's shadow. */
  readonly shadows: boolean;
}

export function Backdrop({ bounds, lighting, shadows }: BackdropProps) {
  const dome = useRef<THREE.Mesh>(null);

  const palette = useMemo(
    () => skyPalette(lighting),
    // Only the fields the palette reads; a walk-speed change must not rebuild it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [
      lighting.sunEnabled,
      lighting.sunElevation,
      lighting.sunIntensity,
      lighting.skyIntensity,
      lighting.skyTemperature,
    ],
  );

  const material = useMemo(
    () =>
      new THREE.ShaderMaterial({
        vertexShader: VERTEX,
        fragmentShader: FRAGMENT,
        side: THREE.BackSide,
        depthWrite: false,
        depthTest: false,
        fog: false,
        toneMapped: false,
        uniforms: {
          uZenith: { value: new THREE.Color() },
          uHorizon: { value: new THREE.Color() },
          uGround: { value: new THREE.Color() },
        },
      }),
    [],
  );

  // Uniforms are updated in place: a new material would recompile the shader
  // on every step of the sun slider.
  useMemo(() => {
    material.uniforms.uZenith.value.setRGB(...palette.zenith, THREE.SRGBColorSpace);
    material.uniforms.uHorizon.value.setRGB(...palette.horizon, THREE.SRGBColorSpace);
    material.uniforms.uGround.value.setRGB(...palette.ground, THREE.SRGBColorSpace);
  }, [material, palette]);

  // Centred on the camera every frame: a sky is infinitely far away.
  useFrame(({ camera }) => {
    dome.current?.position.copy(camera.position);
  });

  const ground = useMemo(() => {
    if (!bounds) return null;
    const cx = (bounds.min[0] + bounds.max[0]) / 2;
    const cz = (bounds.min[2] + bounds.max[2]) / 2;
    const span = Math.max(bounds.max[0] - bounds.min[0], bounds.max[2] - bounds.min[2]);
    return {
      // A hair under the walkable terrain and the grid, so neither z-fights.
      position: [cx, bounds.min[1] - 0.006, cz] as const,
      radius: Math.max(60, span * 4),
    };
  }, [bounds]);

  const groundColour = useMemo(
    () => new THREE.Color().setRGB(...palette.ground, THREE.SRGBColorSpace),
    [palette],
  );

  return (
    <>
      <mesh ref={dome} renderOrder={-1000} frustumCulled={false} material={material}>
        <sphereGeometry args={[50, 32, 16]} />
      </mesh>

      {ground && (
        <mesh
          position={ground.position as unknown as THREE.Vector3Tuple}
          rotation={[-Math.PI / 2, 0, 0]}
          receiveShadow={shadows}
        >
          <circleGeometry args={[ground.radius, 48]} />
          <meshStandardMaterial color={groundColour} roughness={1} metalness={0} />
        </mesh>
      )}
    </>
  );
}
