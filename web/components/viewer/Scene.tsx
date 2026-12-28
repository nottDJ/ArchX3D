"use client";

/**
 * ArchX3D — Scene contents
 * ========================
 * Everything that lives inside the `<Canvas>`: the model, the lighting, the
 * managers that decide what is visible, and the camera controllers.
 *
 * Why this is separate from `Viewer`
 * ---------------------------------
 * Components inside a `<Canvas>` render through React Three Fiber's reconciler,
 * not the DOM one. Mixing scene components and DOM components in one file makes
 * it easy to write a `<div>` that silently becomes an unknown three.js element,
 * and the failure is a blank canvas with no error. Keeping the boundary at a
 * file boundary makes the rule visible: nothing in this file emits HTML.
 *
 * Ordering
 * --------
 * The managers are mounted *after* the model. React runs effects
 * bottom-up-then-in-order, so the model's own preparation pass — shadows,
 * bounding volumes, vertex colours — has already run by the time visibility and
 * roof effects touch the same objects.
 */

import { Grid } from "@react-three/drei";
import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useState } from "react";
import * as THREE from "three";

import { CameraController, type ViewerCommands } from "./CameraController";
import { useCollider } from "./CollisionManager";
import { Lighting } from "./Lighting";
import { LightRig, type FileSun } from "./LightRig";
import { Model } from "./Model";
import { OpeningManager, type Aim } from "./OpeningManager";
import { FloorManager } from "./FloorManager";
import { RoofManager } from "./RoofManager";
import { VisibilityManager, roofVisibleInMode } from "./VisibilityManager";
import { useModelIndex, type ModelIndex, type MovingParts } from "@/hooks/useRoofDetection";
import { Backdrop } from "./Backdrop";
import type { FloorView } from "@/lib/viewer/floors";
import type { Box } from "@/lib/viewer/bounds";
import { boxCenter, boxRadius } from "@/lib/viewer/bounds";
import { isVisibleInMode } from "@/lib/viewer/classify";
import type { Opening } from "@/lib/viewer/openings";
import type { QualityPlan } from "@/lib/viewer/quality";
import { VIEW_MODES, type RoomInfo, type ViewerSettings } from "@/types/viewer";

/**
 * Lamps rendered at once. Every one is evaluated for every pixel, so this is
 * the setting integrated graphics feel most: eight covers the room you are in
 * and its neighbours, and measured a quarter faster than twelve. The rest of
 * the model's lamps wait their turn. See `LightRig.tsx`.
 */
export const LAMP_BUDGET = 8;
export const LAMP_BUDGET_REDUCED = 6;

export interface SceneProps {
  readonly scene: THREE.Group | null;
  /** The model's doors and windows that move. */
  readonly parts: MovingParts | null;
  readonly settings: ViewerSettings;
  /**
   * Effective render quality for this model, from `lib/viewer/quality.ts`.
   * Distinct from `settings`: a heavy model is drawn with shadows off even
   * when the user's preference is on, so the lighting rig must follow this
   * rather than the raw setting or it renders a shadow map nothing uses.
   */
  readonly quality: QualityPlan;
  readonly rooms: readonly RoomInfo[];
  readonly modelUrl: string;
  readonly commandsRef: React.MutableRefObject<ViewerCommands | null>;
  readonly highlightRoom: string | null;
  /** The floors to draw. Not on foot, where the one above is up the stairs. */
  readonly floorView: FloorView;
  readonly onIndexed?: (index: ModelIndex | null) => void;
  readonly onLockChange?: (locked: boolean) => void;
  readonly onRoomChange?: (roomId: string | null) => void;
  /** Whether walk mode has the pointer. */
  readonly pointerLocked: boolean;
  /** The door or window a walker is looking at, or `null`. */
  readonly onAim?: (aim: Aim | null) => void;
  /** One was opened or closed by pointing at it. */
  readonly onToggled?: (opening: Opening) => void;
  readonly onFps?: (fps: number) => void;
  /** Camera position in plan metres and heading in radians, for the minimap. */
  readonly onPose?: (position: readonly [number, number], heading: number) => void;
  /** The model's lamps and sun, reported once per model; see `LightRig`. */
  /** Power the build scaled the model's lamps by, from its manifest. */
  readonly builtLampScale?: number;
  readonly onLightInventory?: (inventory: { lamps: number; sun: FileSun | null }) => void;
}

export function Scene({
  scene,
  parts,
  settings,
  quality,
  rooms,
  modelUrl,
  commandsRef,
  highlightRoom,
  floorView,
  onIndexed,
  onLockChange,
  onRoomChange,
  pointerLocked,
  onAim,
  onToggled,
  onFps,
  onPose,
  builtLampScale,
  onLightInventory,
}: SceneProps) {
  const index = useModelIndex(scene, parts, rooms);
  const collider = useCollider(settings.collisionEnabled ? index : null);
  const invalidate = useThree((state) => state.invalidate);
  const [flying, setFlying] = useState(false);

  useEffect(() => {
    onIndexed?.(index);
  }, [index, onIndexed]);

  /**
   * Request a frame whenever something visual changes outside the frame loop.
   *
   * Orbit mode renders on demand, so a view-mode switch, a lighting change or a
   * newly loaded model would otherwise sit invisible until the user happened to
   * move the camera. This is the single place that guarantees a toggle is seen;
   * the two animated managers additionally invalidate while they are running.
   */
  useEffect(() => {
    invalidate();
  }, [invalidate, settings, index, highlightRoom, floorView, scene]);

  const bounds: Box | null = index?.bounds ?? null;
  const drawnFloors = settings.cameraMode === "orbit" ? floorView : null;
  const roofVisible = roofVisibleInMode(settings.viewMode, settings.showRoof);
  const shows = (VIEW_MODES.find((mode) => mode.id === settings.viewMode) ?? VIEW_MODES[0]).shows;

  return (
    <>
      <Lighting
        bounds={bounds}
        preset={settings.environment}
        exposure={settings.exposure}
        ambientIntensity={settings.ambientIntensity}
        lighting={settings}
        shadows={quality.shadows}
        shadowMapSize={quality.shadowMapSize}
      />

      <LightRig
        scene={scene}
        settings={settings}
        // Fewer lamps when the quality plan had to step down for a heavy model.
        budget={quality.shadowMapSize >= 2048 ? LAMP_BUDGET : LAMP_BUDGET_REDUCED}
        builtScale={builtLampScale}
        onInventory={onLightInventory}
      />

      {/* On foot, outside is a place: sky above, ground to the horizon. From
          an orbit the model stays on its dark drafting surface. */}
      {settings.cameraMode === "walk" && (
        <Backdrop bounds={bounds} rooms={rooms} lighting={settings} shadows={quality.shadows} />
      )}

      {settings.showGrid && settings.cameraMode !== "walk" && <GroundGrid bounds={bounds} />}

      {scene && <Model scene={scene} shadows={quality.shadows} />}

      <VisibilityManager
        index={index}
        viewMode={settings.viewMode}
        // On foot you are in the room already; fading its ceiling away and
        // everything beyond the doorway only spoils the view.
        highlightRoom={settings.cameraMode === "orbit" ? highlightRoom : null}
      />
      <RoofManager index={index} visible={roofVisible} />
      {/* After the two above, whose `visible` it copies to repeated floors. */}
      <FloorManager
        index={index}
        view={drawnFloors}
        apart={settings.cameraMode === "orbit" && highlightRoom !== null}
      />

      {/* Before the camera: a door decides whether it is solid, then the
          walker moves against it. */}
      {index?.openings && (
        <OpeningManager
          index={index}
          openings={index.openings}
          mode={settings.cameraMode}
          locked={pointerLocked}
          collider={collider}
          flying={flying}
          shown={isVisibleInMode("opening", shows, false)}
          floorView={drawnFloors}
          onAim={onAim}
          onToggled={onToggled}
        />
      )}

      <CameraController
        mode={settings.cameraMode}
        bounds={bounds}
        collider={collider}
        rooms={rooms}
        modelUrl={modelUrl}
        ready={Boolean(scene && index)}
        eyeHeight={settings.eyeHeight}
        commandsRef={commandsRef}
        onLockChange={onLockChange}
        onRoomChange={onRoomChange}
        onFlyingChange={setFlying}
      />

      {onFps && <FpsProbe onFps={onFps} />}
      {onPose && <PoseProbe onPose={onPose} />}
    </>
  );
}

// ---------------------------------------------------------------------------
// Pose sampling
// ---------------------------------------------------------------------------

/**
 * Reports the camera's plan position and heading, throttled to 15 Hz.
 *
 * The minimap is a 160-pixel widget; updating it every frame would mean sixty
 * React renders a second for a marker that moves a fraction of a pixel. Fifteen
 * is indistinguishable to the eye and a quarter of the work.
 *
 * Also gated on actual movement — a stationary camera reports nothing, so an
 * idle viewer does no React work at all.
 */
function PoseProbe({
  onPose,
}: {
  onPose: (position: readonly [number, number], heading: number) => void;
}) {
  const state = useMemo(
    () => ({
      elapsed: 0,
      euler: new THREE.Euler(0, 0, 0, "YXZ"),
      lastX: Number.NaN,
      lastZ: Number.NaN,
      lastYaw: Number.NaN,
    }),
    [],
  );

  useFrame(({ camera }, delta) => {
    state.elapsed += delta;
    if (state.elapsed < 1 / 15) return;
    state.elapsed = 0;

    state.euler.setFromQuaternion(camera.quaternion, "YXZ");
    const { x, z } = camera.position;
    const yaw = state.euler.y;

    if (
      Math.abs(x - state.lastX) < 0.01 &&
      Math.abs(z - state.lastZ) < 0.01 &&
      Math.abs(yaw - state.lastYaw) < 0.01
    ) {
      return;
    }

    state.lastX = x;
    state.lastZ = z;
    state.lastYaw = yaw;

    // Viewer space back to plan metres; the inverse of `planToViewer`.
    onPose([x, -z], yaw);
  });

  return null;
}

// ---------------------------------------------------------------------------
// Ground grid
// ---------------------------------------------------------------------------

/**
 * A metric reference plane under the building.
 *
 * Sized and positioned from the model so it reads as a site rather than a
 * backdrop, and faded at the edges so it does not draw a hard horizon line.
 * One-metre cells with a five-metre accent — the spacing an architect reads
 * without being told what it means.
 */
function GroundGrid({ bounds }: { bounds: Box | null }) {
  const config = useMemo(() => {
    if (!bounds) return { size: 60, position: [0, 0, 0] as const, distance: 80 };
    const centre = boxCenter(bounds);
    const radius = Math.max(4, boxRadius(bounds));
    return {
      size: Math.ceil(radius * 5),
      // A hair below the slab, or the two surfaces z-fight along every edge.
      position: [centre[0], bounds.min[1] - 0.002, centre[2]] as const,
      distance: radius * 8,
    };
  }, [bounds]);

  return (
    <Grid
      position={config.position as unknown as THREE.Vector3Tuple}
      args={[config.size, config.size]}
      cellSize={1}
      cellThickness={0.5}
      cellColor="#2a3038"
      sectionSize={5}
      sectionThickness={1}
      sectionColor="#3d4653"
      fadeDistance={config.distance}
      fadeStrength={1.2}
      followCamera={false}
      infiniteGrid={false}
    />
  );
}

// ---------------------------------------------------------------------------
// FPS
// ---------------------------------------------------------------------------

/**
 * Samples frame rate for the development overlay.
 *
 * Averaged over half a second and reported at 2 Hz. A per-frame readout is
 * unreadable, and — more importantly — a `setState` every frame would make the
 * counter itself the thing costing the frames.
 */
function FpsProbe({ onFps }: { onFps: (fps: number) => void }) {
  const state = useMemo(() => ({ frames: 0, elapsed: 0 }), []);

  useFrame((_, delta) => {
    state.frames += 1;
    state.elapsed += delta;
    if (state.elapsed < 0.5) return;
    onFps(state.frames / state.elapsed);
    state.frames = 0;
    state.elapsed = 0;
  });

  return null;
}

/**
 * Applies renderer settings that have no declarative equivalent.
 *
 * Exported for `Viewer` to mount inside the canvas; kept here so every
 * scene-side concern stays in the scene-side file.
 */
export function RendererSettings({ shadows }: { shadows: boolean }) {
  const gl = useThree((state) => state.gl);

  useEffect(() => {
    gl.shadowMap.enabled = shadows;
    // Filtered (soft-edged) shadows — the right default for architectural
    // surfaces, which are large, flat and unforgiving of the stair-stepping a
    // hard shadow map produces. three r185 deprecated PCFSoftShadowMap and
    // substitutes PCFShadowMap with a console warning on every load; asking
    // for PCF directly renders the same image without the warning.
    gl.shadowMap.type = THREE.PCFShadowMap;
    gl.shadowMap.needsUpdate = true;
  }, [gl, shadows]);

  return null;
}
