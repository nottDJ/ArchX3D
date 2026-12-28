"use client";

/**
 * ArchX3D — Which floors are drawn, and how
 * =========================================
 * Applies the floor view (`lib/viewer/floors.ts`) and draws repeated plans
 * together (`lib/viewer/repeats.ts`).
 *
 * Both are here because both put meshes on `INACTIVE_LAYER`, and two effects
 * writing the same field race. Repeats are only drawn together while the whole
 * building is shown and no room is picked out: a floor left out, or a room lit
 * among dimmed ones, needs its own meshes, and by then few are left to draw.
 */

import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo } from "react";
import * as THREE from "three";

import type { ModelIndex } from "@/hooks/useRoofDetection";
import { drawnOnFloor, floorAt, floorShown, type FloorView } from "@/lib/viewer/floors";
import { INACTIVE_LAYER } from "@/lib/viewer/layers";
import { openingElevation } from "@/lib/viewer/openings";
import { disposeRepeats, repeatGroups } from "@/lib/viewer/repeats";

export interface FloorManagerProps {
  readonly index: ModelIndex | null;
  readonly view: FloorView;
  /** A room is picked out, so its meshes are drawn apart from their repeats. */
  readonly apart: boolean;
}

export function FloorManager({ index, view, apart }: FloorManagerProps) {
  const scene = useThree((state) => state.scene);
  const invalidate = useThree((state) => state.invalidate);

  const repeats = useMemo(() => {
    if (!index) return [];
    for (const { object } of index.entries) object.updateWorldMatrix(true, false);
    return repeatGroups(
      index.entries.map(({ object, classification }) => ({ object, kind: classification.kind })),
      index.moving,
    );
  }, [index]);

  useEffect(() => {
    if (repeats.length === 0) return;
    // Beside the model and not in it: nothing that walks the model sees these.
    const group = new THREE.Group();
    group.name = "RepeatedFloors";
    for (const { instances } of repeats) group.add(instances);
    scene.add(group);
    return () => {
      scene.remove(group);
      disposeRepeats(repeats);
    };
  }, [repeats, scene]);

  const together = view === null && !apart;

  useEffect(() => {
    if (!index) return;
    const stand = new Set<THREE.Object3D>();
    if (together) for (const { meshes } of repeats) for (const mesh of meshes) stand.add(mesh);
    const changed: THREE.Object3D[] = [];
    for (const { object } of index.entries) {
      if (!(object as THREE.Mesh).isMesh) continue;
      if (stand.has(object) || !drawnOnFloor(index.floors, object, batchSafe(object, view))) {
        object.layers.set(INACTIVE_LAYER);
        changed.push(object);
      }
    }

    const bases = index.floors.list.map((floor) => floor.elevation);
    const openings = index.openings;
    if (openings) {
      openings.shown = (opening) =>
        floorShown(view, floorAt(bases, openingElevation(opening)));
      index.showLeaves(openings.shown);
    }
    invalidate();
    return () => {
      for (const object of changed) object.layers.set(0);
      if (openings) {
        openings.shown = () => true;
        index.showLeaves(openings.shown);
      }
    };
  }, [index, view, together, repeats, invalidate]);

  // What the view modes, the roof toggle and the shadow setting did to the
  // file's own meshes, done to what is drawn in their place.
  useFrame(() => {
    for (const { instances, meshes } of repeats) {
      instances.visible = together && meshes[0].visible;
      instances.castShadow = meshes[0].castShadow;
      instances.receiveShadow = meshes[0].receiveShadow;
    }
  });

  return null;
}

/** The batches of moving leaves hold every floor and hide their own; see `showLeaves`. */
function batchSafe(object: THREE.Object3D, view: FloorView): FloorView {
  return (object as THREE.BatchedMesh).isBatchedMesh ? null : view;
}
