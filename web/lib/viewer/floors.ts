/**
 * ArchX3D — The floors of a building, in the viewer
 * =================================================
 * Which storey each thing in the model is on, and which storeys are drawn.
 *
 * A tower is unreadable whole: thirty identical floors hide the one you want to
 * see. So one floor can be looked at alone, or the building cut at a floor and
 * seen from above, as a physical model is lifted apart.
 *
 * How a storey is found
 * ---------------------
 * The building's fabric carries `archx3d_elevation`. Furniture carries only its
 * room, whose elevation the manifest gives. Anything else is placed by its
 * height. Never by the mesh: storeys that repeat a plan share their meshes, so
 * the same geometry stands on nine floors and only its node says which.
 *
 * Hidden by layer, not by `visible`
 * ---------------------------------
 * The view modes and the roof toggle own `visible`. A floor hidden through it
 * would come back the next time either changed. Things on `INACTIVE_LAYER` are
 * not drawn whatever `visible` says; see `layers.ts`.
 */

import * as THREE from "three";

import type { RoomInfo } from "../../types/viewer";

/** Storeys closer than this are one, split levels included. As for rooms. */
export const STOREY_GAP = 1.5;

export interface Floor {
  /** 0 is the lowest. */
  readonly index: number;
  readonly label: string;
  /** Height above the model's datum, metres. */
  readonly elevation: number;
  /** Largest first. */
  readonly rooms: readonly RoomInfo[];
}

/** One floor alone, or everything from the bottom up to it. `null` is all. */
export type FloorView = { readonly mode: "only" | "up-to"; readonly floor: number } | null;

export interface Floors {
  readonly list: readonly Floor[];
  /** The floor a mesh stands on; a mesh of no floor, or of several, is absent. */
  readonly of: ReadonlyMap<THREE.Object3D, number>;
  /** Ceilings and roofs, by the floor they cover. */
  readonly covers: ReadonlyMap<THREE.Object3D, number>;
}

function finite(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** What a node or the nearest thing around it says, up to the scene root. */
function said(object: THREE.Object3D, key: string): unknown {
  for (let node: THREE.Object3D | null = object; node; node = node.parent) {
    const value = node.userData?.[key];
    if (value !== undefined && value !== null && value !== "") return value;
  }
  return undefined;
}

/** Storeys from the heights of the fabric and the rooms, lowest first. */
export function floorsOf(
  rooms: readonly RoomInfo[],
  elevations: Iterable<number> = [],
): Floor[] {
  const heights = [...new Set([...elevations, ...rooms.map((r) => r.elevation)])].sort((a, b) => a - b);
  const bases: number[] = [];
  for (const height of heights) {
    if (bases.length === 0 || height - bases[bases.length - 1] >= STOREY_GAP) bases.push(height);
  }
  const on: RoomInfo[][] = bases.map(() => []);
  for (const room of rooms) on[floorAt(bases, room.elevation)]?.push(room);
  return bases.map((elevation, index) => {
    const own = on[index].sort((a, b) => b.area_m2 - a.area_m2);
    const names = new Set(own.map((r) => r.level_name).filter(Boolean));
    return {
      index,
      label: names.size === 1 ? [...names][0]! : `Level ${index + 1}`,
      elevation,
      rooms: own,
    };
  });
}

/** A whole floor as one place to look at. `null` for one without rooms. */
export function floorPlace(floor: Floor | undefined): RoomInfo | null {
  const first = floor?.rooms[0];
  if (!floor || !first) return null;
  const all = (pick: (room: RoomInfo) => number, least: boolean) =>
    floor.rooms.reduce((v, r) => (least ? Math.min(v, pick(r)) : Math.max(v, pick(r))), pick(first));
  const min = [all((r) => r.bounds_min[0], true), all((r) => r.bounds_min[1], true)] as const;
  const max = [all((r) => r.bounds_max[0], false), all((r) => r.bounds_max[1], false)] as const;
  return {
    ...first, id: `floor-${floor.index}`, name: floor.label, elevation: floor.elevation,
    bounds_min: min, bounds_max: max, polygon: [],
  };
}

/** Index of the floor a height belongs to: the highest one not above it. */
export function floorAt(bases: readonly number[], height: number): number {
  let found = 0;
  for (let i = 0; i < bases.length; i += 1) if (height >= bases[i] - 1e-3) found = i;
  return found;
}

/**
 * Put every mesh on its floor.
 *
 * `datum` is the world height room elevations are measured from. Lights are
 * left alone: `LightRig` decides which of them are lit.
 */
export function assignFloors(
  entries: Iterable<{ readonly object: THREE.Object3D; readonly kind: string }>,
  rooms: readonly RoomInfo[],
  datum: number,
): Floors {
  const byRoom = new Map(rooms.map((room) => [room.id, room.elevation]));
  const heights = new Map<THREE.Object3D, number>();
  const loose: THREE.Mesh[] = [];
  const covering: THREE.Object3D[] = [];
  const stated: number[] = [];

  for (const { object, kind } of entries) {
    const mesh = object as THREE.Mesh;
    // A batch holds the leaves of every floor; see `openingBatches.ts`.
    if (!mesh.isMesh || (mesh as THREE.BatchedMesh).isBatchedMesh) continue;
    if (kind === "roof") covering.push(mesh);
    const elevation = finite(said(mesh, "archx3d_elevation"));
    if (elevation !== null) {
      heights.set(mesh, elevation);
      // A roof slab on its own above the top storey is not a storey.
      if (kind !== "roof") stated.push(elevation);
      continue;
    }
    const room = byRoom.get(String(said(mesh, "archx3d_room") ?? ""));
    if (room !== undefined) heights.set(mesh, room);
    else loose.push(mesh);
  }

  const list = floorsOf(rooms, stated);
  const bases = list.map((floor) => floor.elevation);
  const of = new Map<THREE.Object3D, number>();
  if (bases.length === 0) return { list, of, covers: new Map() };
  for (const [mesh, height] of heights) of.set(mesh, floorAt(bases, height));
  const box = new THREE.Box3();
  for (const mesh of loose) {
    box.setFromObject(mesh);
    if (box.isEmpty()) continue;
    // By its foot, let in a little: a slab's underside is below its floor.
    const foot = Math.min(box.min.y + 0.25, (box.min.y + box.max.y) / 2);
    // One that stands through several storeys belongs to none of them.
    if (box.max.y - box.min.y > 2 * STOREY_GAP + 2.5) continue;
    of.set(mesh, floorAt(bases, foot - datum));
  }
  const covers = new Map<THREE.Object3D, number>();
  for (const mesh of covering) {
    const floor = of.get(mesh);
    if (floor !== undefined) covers.set(mesh, floor);
  }
  return { list, of, covers };
}

/** Whether a floor is drawn. */
export function floorShown(view: FloorView, floor: number): boolean {
  if (!view) return true;
  return view.mode === "only" ? floor === view.floor : floor <= view.floor;
}

/**
 * Whether a mesh is drawn, by its floor alone.
 *
 * The ceiling over the topmost floor shown is taken off: the point of cutting a
 * building at a floor is to look into it.
 */
export function drawnOnFloor(floors: Floors, object: THREE.Object3D, view: FloorView): boolean {
  if (!view) return true;
  const floor = floors.of.get(object);
  // Belongs to no floor: kept with the whole building, left out of one floor.
  if (floor === undefined) return view.mode === "up-to";
  if (floors.covers.get(object) === view.floor) return false;
  return floorShown(view, floor);
}

/** The view a click on a floor asks for, dropped when it is what is shown. */
export function toggleFloor(view: FloorView, mode: "only" | "up-to", floor: number): FloorView {
  return view && view.mode === mode && view.floor === floor ? null : { mode, floor };
}
