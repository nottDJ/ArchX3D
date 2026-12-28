/**
 * ArchX3D — Drawing many leaves at once
 * =====================================
 * One draw call per material for all the moving leaves, however many there are.
 *
 * Draw calls are what a building costs to render (`quality.ts`). A leaf has to
 * be its own object to move, and a door is a panel, a handle and often a pane,
 * so five storeys of doors and windows would add over a thousand of them — and
 * push a house that used to be drawn with shadows over the line where the
 * quality plan takes them away.
 *
 * `BatchedMesh` keeps the objects separate and the call single: every part
 * keeps its own matrix, and moving a door rewrites that one matrix. The file's
 * own meshes stay in the scene as the source of those matrices, on a layer no
 * camera draws.
 *
 * A part that cannot be batched — several materials, a skin — is simply drawn
 * as itself. The leaf moves the same way.
 */

import * as THREE from "three";

import { INACTIVE_LAYER } from "./layers";
import type { Opening, Openings } from "./openings";

/** What the rest of the viewer must know about the leaves' meshes. */
export interface LeafMeshes {
  /** Meshes a batch draws in their stead. */
  readonly replaced: ReadonlySet<THREE.Object3D>;
  /** Everything that moves, batches included: never part of the fixed collision mesh. */
  readonly moving: ReadonlySet<THREE.Object3D>;
  /** Draw only the leaves of openings that pass. One batch holds every floor's. */
  show(shown: (opening: Opening) => boolean): void;
}

/** Parts can share a batch when their material and vertex layout are the same. */
function batchKey(mesh: THREE.Mesh): string | null {
  const { geometry, material } = mesh;
  if (!geometry?.getAttribute("position") || Array.isArray(material)) return null;
  if ((mesh as THREE.SkinnedMesh).isSkinnedMesh || Object.keys(geometry.morphAttributes).length > 0) {
    return null;
  }
  const layout = Object.keys(geometry.attributes)
    .sort()
    .map((name) => {
      const attribute = geometry.attributes[name];
      return `${name}:${attribute.itemSize}:${attribute.normalized}:${attribute.array.constructor.name}`;
    });
  return [material.uuid, geometry.index ? "indexed" : "plain", ...layout].join("|");
}

/**
 * Batch every leaf under `root` and keep the batches in step with `openings`.
 *
 * `root` must sit at the scene's origin, as the viewer always places a model.
 */
export function batchLeaves(root: THREE.Object3D, openings: Openings): LeafMeshes {
  const replaced = new Set<THREE.Object3D>();
  const moving = new Set<THREE.Object3D>();
  const groups = new Map<string, Array<{ mesh: THREE.Mesh; opening: Opening; travel: number }>>();

  for (const opening of openings.list) {
    for (const leaf of opening.leaves) {
      for (const mesh of leaf.parts) {
        moving.add(mesh);
        const key = batchKey(mesh);
        if (!key) continue;
        const group = groups.get(key);
        const part = { mesh, opening, travel: leaf.travel };
        if (group) group.push(part);
        else groups.set(key, [part]);
      }
    }
  }

  const slots = new Map<Opening, Array<{ batch: THREE.BatchedMesh; id: number; mesh: THREE.Mesh }>>();

  for (const parts of groups.values()) {
    const geometries = new Set(parts.map((part) => part.mesh.geometry));
    let vertices = 0;
    let indices = 0;
    for (const geometry of geometries) {
      vertices += geometry.getAttribute("position").count;
      indices += geometry.index?.count ?? 0;
    }

    // A copy, because a material drawn both in and out of a batch would swap
    // shader programs twice a frame.
    const material = (parts[0].mesh.material as THREE.Material).clone();
    const batch = new THREE.BatchedMesh(parts.length, vertices, indices, material);
    batch.name = "OpeningLeaves";
    batch.userData = { archx3d_kind: "opening" };

    const ids = new Map<THREE.BufferGeometry, number>();
    for (const geometry of geometries) ids.set(geometry, batch.addGeometry(geometry));

    for (const { mesh, opening } of parts) {
      const id = batch.addInstance(ids.get(mesh.geometry)!);
      batch.setMatrixAt(id, mesh.matrixWorld);
      const list = slots.get(opening);
      if (list) list.push({ batch, id, mesh });
      else slots.set(opening, [{ batch, id, mesh }]);
      mesh.layers.set(INACTIVE_LAYER);
      replaced.add(mesh);
    }

    // Measured once, with room for every leaf at full reach, so an open door
    // is not culled with the closed ones.
    const travel = Math.max(...parts.map((part) => part.travel));
    batch.computeBoundingSphere();
    if (batch.boundingSphere) batch.boundingSphere.radius += travel;

    root.add(batch);
    batch.updateMatrixWorld(true);
    moving.add(batch);
  }

  openings.onPosed = (opening) => {
    for (const { batch, id, mesh } of slots.get(opening) ?? []) {
      batch.setMatrixAt(id, mesh.matrixWorld);
    }
  };

  const show = (shown: (opening: Opening) => boolean) => {
    for (const [opening, list] of slots) {
      const visible = shown(opening);
      for (const { batch, id } of list) batch.setVisibleAt(id, visible);
    }
  };

  return { replaced, moving, show };
}

/** Triangles a mesh puts on screen; a batch draws its geometries many times over. */
export function drawnTriangles(mesh: THREE.Mesh): number {
  const batch = mesh as THREE.BatchedMesh;
  if (batch.isBatchedMesh) {
    let count = 0;
    for (let id = 0; id < batch.instanceCount; id += 1) {
      count += (batch.getGeometryRangeAt(batch.getGeometryIdAt(id))?.count ?? 0) / 3;
    }
    return count;
  }
  const { geometry } = mesh;
  if (!geometry) return 0;
  if (geometry.index) return geometry.index.count / 3;
  const position = geometry.getAttribute("position");
  return position ? position.count / 3 : 0;
}
