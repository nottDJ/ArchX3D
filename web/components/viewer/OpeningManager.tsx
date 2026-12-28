"use client";

/**
 * ArchX3D — Opening and closing doors and windows
 * ===============================================
 * Runs the motion, and turns clicks and keys into it. What a leaf does and
 * blocks is decided in `lib/viewer/openings.ts`; this only asks.
 *
 * Two ways to point
 * -----------------
 * In orbit, click a leaf. A press that moves is an orbit, not a click.
 *
 * On foot the pointer is locked and there is no cursor, so the middle of the
 * view points: look at a door within reach and press E or click. Without
 * collision E already means "fly up", and there only the click works.
 *
 * Frames
 * ------
 * Orbit renders on demand. A toggle asks for one frame and each frame of a
 * motion asks for the next, so rendering stops when the last leaf does.
 */

import { useFrame, useThree } from "@react-three/fiber";
import { useCallback, useEffect, useMemo, useRef } from "react";
import * as THREE from "three";

import { drawnOnFloor, type FloorView } from "@/lib/viewer/floors";
import { CAPSULE, type Collider } from "@/lib/viewer/collider";
import { clampDelta } from "@/lib/viewer/movement";
import { ClickGesture, type Body, type Opening, type Openings } from "@/lib/viewer/openings";
import { getSettings } from "@/lib/viewer/settings";
import type { ModelIndex } from "@/hooks/useRoofDetection";
import type { CameraMode } from "@/types/viewer";

/** How far away a door can be opened on foot, metres. */
const REACH = 2;

/** A leaf sits in its frame: things this close in front of it are not in the way. */
const FRAME_DEPTH = 0.06;

/** Least time between looks under a hovering cursor, ms. */
const HOVER_INTERVAL = 60;

/** Below this, a surface is glass or a dimmed room, and you point through it. */
const SEE_THROUGH = 0.5;

/** The door or window a walker is looking at, and what pressing E would do. */
export interface Aim {
  readonly opening: Opening;
  readonly open: boolean;
  /** It has been told to close and is waiting for the walker to step away. */
  readonly waiting: boolean;
  /** False in free flight, where E climbs and only a click works. */
  readonly key: boolean;
}

export interface OpeningManagerProps {
  readonly index: ModelIndex;
  readonly openings: Openings;
  readonly mode: CameraMode;
  /** Walk mode has the pointer, so the middle of the view is what points. */
  readonly locked: boolean;
  readonly collider: Collider | null;
  /** No floor underfoot: collision off, or nowhere to stand. */
  readonly flying: boolean;
  /** Whether the view mode draws doors and windows. */
  readonly shown: boolean;
  /** The floors that are drawn. */
  readonly floorView: FloorView;
  readonly onAim?: (aim: Aim | null) => void;
  /** Called when the user opens or closes one by pointing at it. */
  readonly onToggled?: (opening: Opening) => void;
}

export function OpeningManager({
  index,
  openings,
  mode,
  locked,
  collider,
  flying,
  shown,
  floorView,
  onAim,
  onToggled,
}: OpeningManagerProps) {
  const camera = useThree((state) => state.camera);
  const gl = useThree((state) => state.gl);
  const events = useThree((state) => state.events);
  const invalidate = useThree((state) => state.invalidate);

  // Where the camera controllers listen: they capture the pointer to this
  // element, so nothing beneath it hears the end of a drag.
  const surface = (events.connected ?? gl.domElement) as HTMLElement;

  const running = useRef(false);
  const aimed = useRef<Opening | null>(null);
  const reported = useRef("");

  const scratch = useMemo(() => {
    const body: Body = {
      top: new THREE.Vector3(),
      bottom: new THREE.Vector3(),
      radius: CAPSULE.radius,
    };
    return {
      body,
      ray: new THREE.Ray(),
      caster: new THREE.Raycaster(),
      pointer: new THREE.Vector2(),
      lessMotion: window.matchMedia("(prefers-reduced-motion: reduce)"),
    };
  }, []);

  const walking = mode === "walk";

  // Any toggle, wherever it came from, needs the frame that starts it.
  useEffect(() => openings.subscribe(() => invalidate()), [openings, invalidate]);

  /** Whether anything drawn, other than the leaves, is nearer than `distance`. */
  const drawnBefore = useCallback(
    (ray: THREE.Ray, distance: number): boolean => {
      const { caster } = scratch;
      caster.ray.copy(ray);
      caster.near = 0;
      caster.far = Math.max(0, distance - FRAME_DEPTH);
      const hits: THREE.Intersection[] = [];
      for (const { object } of index.entries) {
        const mesh = object as THREE.Mesh;
        if (!mesh.isMesh || !mesh.visible || index.moving.has(mesh)) continue;
        // By its floor and not by its layer: a repeated mesh is off its layer
        // while an instance is drawn in its place, and is seen all the same.
        if (!drawnOnFloor(index.floors, mesh, floorView)) continue;
        hits.length = 0;
        mesh.raycast(caster, hits);
        for (const { face } of hits) {
          const material = Array.isArray(mesh.material)
            ? mesh.material[face?.materialIndex ?? 0]
            : mesh.material;
          if (!material.transparent || material.opacity >= SEE_THROUGH) return true;
        }
      }
      return false;
    },
    [index, scratch, floorView],
  );

  const toggle = useCallback(
    (opening: Opening) => {
      openings.toggle(opening);
      onToggled?.(opening);
    },
    [openings, onToggled],
  );

  // -- Motion ------------------------------------------------------------

  // Mounted before the camera controllers, so a leaf has decided whether it is
  // solid before the walker is moved against it.
  useFrame((_, delta) => {
    let body: Body | null = null;
    if (walking) {
      const { top, bottom, radius } = scratch.body;
      const height = Math.max(getSettings().eyeHeight, radius * 2 + 0.05);
      top.copy(camera.position);
      bottom.copy(camera.position);
      top.y -= radius;
      bottom.y += radius - height;
      body = scratch.body;
    }

    // Rendering on demand, the first frame's delta is all the time since the
    // last one. Counting it would finish the motion before it was seen.
    const dt = scratch.lessMotion.matches ? Infinity : running.current ? clampDelta(delta) : 0;
    running.current = openings.tick(dt, body);
    if (running.current) invalidate();

    // -- What the walker is looking at
    let aim: Opening | null = null;
    if (walking && locked) {
      const { ray } = scratch;
      ray.origin.copy(camera.position);
      camera.getWorldDirection(ray.direction);
      aim =
        openings.pick(ray, REACH, (distance) =>
          collider ? collider.blocks(ray, distance - FRAME_DEPTH) : drawnBefore(ray, distance),
        )?.opening ?? null;
    }
    aimed.current = aim;

    const said = aim ? `${aim.key}|${aim.open}|${aim.waiting}|${flying}` : "";
    if (said !== reported.current) {
      reported.current = said;
      onAim?.(aim && { opening: aim, open: aim.open, waiting: aim.waiting, key: !flying });
    }
  });

  useEffect(
    () => () => {
      aimed.current = null;
      reported.current = "";
      onAim?.(null);
    },
    [openings, onAim],
  );

  // -- On foot -----------------------------------------------------------
  useEffect(() => {
    if (!walking || !locked) return;

    const act = () => {
      if (aimed.current) toggle(aimed.current);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.code !== "KeyE" || event.repeat || flying) return;
      act();
    };
    const onMouseDown = (event: MouseEvent) => {
      if (event.button === 0) act();
    };

    window.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onMouseDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onMouseDown);
    };
  }, [walking, flying, locked, toggle]);

  // -- In orbit ----------------------------------------------------------
  useEffect(() => {
    if (walking || !shown) return;

    const gesture = new ClickGesture();
    let hoverAt = 0;

    const under = (event: PointerEvent): Opening | null => {
      const { caster, pointer, ray } = scratch;
      const rect = gl.domElement.getBoundingClientRect();
      pointer.set(
        ((event.clientX - rect.left) / rect.width) * 2 - 1,
        1 - ((event.clientY - rect.top) / rect.height) * 2,
      );
      caster.setFromCamera(pointer, camera);
      ray.copy(caster.ray);
      return openings.pick(ray, Infinity, (distance) => drawnBefore(ray, distance))?.opening ?? null;
    };

    const onDown = (event: PointerEvent) =>
      gesture.down(event.pointerId, event.clientX, event.clientY, event.button);
    const onMove = (event: PointerEvent) => {
      gesture.move(event.pointerId, event.clientX, event.clientY);
      if (event.buttons !== 0 || event.pointerType === "touch") return;
      if (event.timeStamp - hoverAt < HOVER_INTERVAL) return;
      hoverAt = event.timeStamp;
      surface.style.cursor = under(event) ? "pointer" : "";
    };
    const onUp = (event: PointerEvent) => {
      if (!gesture.up(event.pointerId, event.clientX, event.clientY)) return;
      const opening = under(event);
      if (opening) toggle(opening);
    };
    const onCancel = (event: PointerEvent) => gesture.cancel(event.pointerId);

    surface.addEventListener("pointerdown", onDown);
    surface.addEventListener("pointermove", onMove);
    surface.addEventListener("pointerup", onUp);
    surface.addEventListener("pointercancel", onCancel);
    return () => {
      surface.removeEventListener("pointerdown", onDown);
      surface.removeEventListener("pointermove", onMove);
      surface.removeEventListener("pointerup", onUp);
      surface.removeEventListener("pointercancel", onCancel);
      surface.style.cursor = "";
    };
  }, [walking, shown, camera, gl, surface, openings, scratch, drawnBefore, toggle]);

  return null;
}
