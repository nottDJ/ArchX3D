"use client";

/**
 * ArchX3D — The model's own lights
 * ================================
 * Takes the lights that came in the GLB and renders them in a way a browser
 * can afford, under the user's control.
 *
 * Why not just leave them in the scene
 * ------------------------------------
 * three.js compiles every light into every material's fragment shader. A
 * furnished apartment exports a lamp per fixture; a 250-room clinic exports
 * one per room. Well before that the shader runs out of uniforms, fails to
 * compile, and the model draws black — and long before it fails, it is slow.
 * Toggling `visible` to thin them out is not an option either: the view modes
 * own `visible` (`VisibilityManager`), and two writers race.
 *
 * So every file light is moved to a render layer the camera does not see, and
 * a fixed pool of point lights — `LAMP_BUDGET`, owned here — stands in for the
 * lamps nearest the camera, re-chosen as it moves. The pool never changes
 * size, so the shader never recompiles mid-walk. A spot light is stood in for
 * by a point light of the same intensity: interior spots here are downlights,
 * and the difference inside a room is small next to the cost of a second
 * light type changing the shader.
 *
 * The file's directional light (the build's sun) goes to the hidden layer
 * too; the viewer's own sun in `Lighting.tsx` replaces it, aimed from the
 * manifest's lighting. What was found is reported to the viewer so "As built"
 * can use it for a file that predates the manifest's lighting block.
 */

import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";

import { kelvinToRgb, nearestIndices } from "@/lib/viewer/lighting";
import { LAMP_WHITE_BALANCE, lampExposure } from "@/lib/viewer/lights";
import type { ViewerSettings } from "@/types/viewer";

/** A layer no camera renders. Lights on it contribute nothing and cost nothing. */
const INACTIVE_LAYER = 31;

/** How often the nearest lamps are re-chosen while the camera moves. */
const RESELECT_SECONDS = 0.2;

/** Soft light that travels with the camera, in viewer units. */
const HEADLIGHT_INTENSITY = 1.6;

const WHITE = new THREE.Color(1, 1, 1);

interface Lamp {
  readonly light: THREE.PointLight | THREE.SpotLight;
  readonly position: [number, number, number];
  readonly intensity: number;
  readonly color: THREE.Color;
  readonly distance: number;
  readonly decay: number;
}

export interface FileSun {
  /** Unit vector toward the sun, viewer space. */
  readonly direction: readonly [number, number, number];
  /** Intensity as the file gave it: glTF directional lights are in lux. */
  readonly lux: number;
}

export interface LightRigProps {
  readonly scene: THREE.Group | null;
  readonly settings: Pick<
    ViewerSettings,
    "interiorLights" | "interiorIntensity" | "interiorTint" | "interiorTemperature" | "headlight"
  >;
  /** Proxy lamps to render; fewer on a model the quality plan reduced. */
  readonly budget: number;
  /** Power the build scaled its lamps by; see `lampExposure`. */
  readonly builtScale?: number;
  /** The file's lamps and sun, once per loaded model. */
  readonly onInventory?: (inventory: { lamps: number; sun: FileSun | null }) => void;
}

export function LightRig({ scene, settings, budget, builtScale = 1, onInventory }: LightRigProps) {
  const invalidate = useThree((state) => state.invalidate);

  // -- Inventory: what the file carries -------------------------------------
  const inventory = useMemo(() => {
    const lamps: Lamp[] = [];
    let sun: FileSun | null = null;
    const hidden: THREE.Light[] = [];
    if (!scene) return { lamps, sun, hidden };

    scene.updateMatrixWorld(true);
    const position = new THREE.Vector3();
    const direction = new THREE.Vector3();
    scene.traverse((object) => {
      const light = object as THREE.Light;
      if (!light.isLight) return;
      hidden.push(light);
      if ((light as THREE.PointLight).isPointLight || (light as THREE.SpotLight).isSpotLight) {
        const lamp = light as THREE.PointLight | THREE.SpotLight;
        lamp.getWorldPosition(position);
        lamps.push({
          light: lamp,
          position: [position.x, position.y, position.z],
          intensity: lamp.intensity,
          color: lamp.color.clone().lerp(WHITE, LAMP_WHITE_BALANCE),
          distance: lamp.distance,
          decay: lamp.decay,
        });
      } else if ((light as THREE.DirectionalLight).isDirectionalLight && !sun) {
        // GLTFLoader aims a directional light down its local -Z, so its
        // world +Z is the direction *toward* the sun.
        light.getWorldDirection(direction);
        sun = { direction: [direction.x, direction.y, direction.z], lux: light.intensity };
      }
    });
    const exposure = lampExposure(
      lamps.map((lamp) => lamp.intensity),
      builtScale,
    );
    return {
      lamps: lamps.map((lamp) => ({ ...lamp, intensity: lamp.intensity * exposure })),
      sun,
      hidden,
    };
  }, [scene, builtScale]);

  useEffect(() => {
    for (const light of inventory.hidden) light.layers.set(INACTIVE_LAYER);
    onInventory?.({ lamps: inventory.lamps.length, sun: inventory.sun });
    return () => {
      for (const light of inventory.hidden) light.layers.set(0);
    };
  }, [inventory, onInventory]);

  // -- The pool --------------------------------------------------------------
  const pool = useMemo(
    () =>
      Array.from({ length: Math.max(0, budget) }, () => {
        const proxy = new THREE.PointLight(0xffffff, 0, 0, 2);
        proxy.castShadow = false;
        return proxy;
      }),
    [budget],
  );
  useEffect(() => () => pool.forEach((proxy) => proxy.dispose()), [pool]);

  const headlight = useMemo(() => new THREE.PointLight(0xffffff, 0, 14, 2), []);
  useEffect(() => () => headlight.dispose(), [headlight]);

  const tint = useMemo(() => {
    const [r, g, b] = kelvinToRgb(settings.interiorTemperature);
    return new THREE.Color().setRGB(r, g, b);
  }, [settings.interiorTemperature]);

  const state = useRef({ elapsed: RESELECT_SECONDS, last: new THREE.Vector3(Infinity, 0, 0), dirty: true });

  // Any control change re-applies on the next frame, and asks for one: orbit
  // mode renders on demand.
  useEffect(() => {
    state.current.dirty = true;
    invalidate();
  }, [settings, inventory, pool, tint, invalidate]);

  useFrame(({ camera }, delta) => {
    const s = state.current;
    headlight.position.copy(camera.position);
    headlight.intensity = settings.headlight ? HEADLIGHT_INTENSITY : 0;

    s.elapsed += delta;
    const moved = camera.position.distanceToSquared(s.last) > 0.25;
    if (!s.dirty && !(moved && s.elapsed >= RESELECT_SECONDS)) return;
    s.elapsed = 0;
    s.dirty = false;
    s.last.copy(camera.position);

    const on = settings.interiorLights && settings.interiorIntensity > 0;
    const chosen = on
      ? nearestIndices(
          inventory.lamps.map((lamp) => lamp.position),
          [camera.position.x, camera.position.y, camera.position.z],
          pool.length,
        )
      : [];

    pool.forEach((proxy, slot) => {
      const lamp = chosen[slot] === undefined ? undefined : inventory.lamps[chosen[slot]];
      if (!lamp) {
        proxy.intensity = 0;
        return;
      }
      proxy.position.set(lamp.position[0], lamp.position[1], lamp.position[2]);
      proxy.intensity = lamp.intensity * settings.interiorIntensity;
      proxy.color.copy(settings.interiorTint ? tint : lamp.color);
      proxy.distance = lamp.distance;
      proxy.decay = lamp.decay;
    });
  });

  return (
    <>
      {pool.map((proxy, slot) => (
        <primitive key={slot} object={proxy} />
      ))}
      <primitive object={headlight} />
    </>
  );
}
