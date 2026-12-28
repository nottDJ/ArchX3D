/**
 * ArchX3D — Drawing a repeated plan once
 * ======================================
 * Storeys that repeat a plan share their meshes in the file, which keeps it
 * small and its loading short. Drawing is another matter: each node is a draw
 * call of its own, and draw calls are what a building costs (`quality.ts`).
 * Forty floors of sixty pieces are 2,400 of them.
 *
 * So meshes with the same geometry and material are drawn together, as
 * instances of one. The cost then follows the plans that were drawn and not the
 * floors that were built.
 *
 * The file's own meshes stay as they are and go on being what everything else
 * sees: classification, floors, room highlight, collision. They only step aside
 * while nothing asks to treat one of them apart (`FloorManager`).
 */

import * as THREE from "three";

export interface RepeatGroup {
  /** Drawn in place of `meshes`. */
  readonly instances: THREE.InstancedMesh;
  readonly meshes: readonly THREE.Mesh[];
}

/** Meshes that can be drawn together, or `null` for one that has to stay alone. */
function groupKey(mesh: THREE.Mesh, kind: string): string | null {
  const { geometry, material } = mesh;
  if (!geometry?.getAttribute("position") || !material || Array.isArray(material)) return null;
  if ((mesh as THREE.SkinnedMesh).isSkinnedMesh || (mesh as THREE.InstancedMesh).isInstancedMesh) return null;
  if ((mesh as THREE.BatchedMesh).isBatchedMesh || mesh.children.length > 0) return null;
  if (Object.keys(geometry.morphAttributes).length > 0) return null;
  // Panes are sorted back to front one by one; instances of one mesh are not.
  if (material.transparent) return null;
  // A mirrored placement turns its faces round, for the whole draw call.
  const mirrored = mesh.matrixWorld.determinant() < 0;
  // The kind, because the view modes hide one kind and not another.
  return `${geometry.uuid}|${material.uuid}|${kind}|${mirrored}`;
}

type Entry = { readonly object: THREE.Object3D; readonly kind: string };

function grouped(entries: Iterable<Entry>, skip: ReadonlySet<THREE.Object3D>): THREE.Mesh[][] {
  const groups = new Map<string, THREE.Mesh[]>();
  for (const { object, kind } of entries) {
    const mesh = object as THREE.Mesh;
    if (!mesh.isMesh || skip.has(mesh)) continue;
    const key = groupKey(mesh, kind);
    if (!key) continue;
    const group = groups.get(key);
    if (group) group.push(mesh);
    else groups.set(key, [mesh]);
  }
  return [...groups.values()].filter((group) => group.length > 1);
}

/** How many draws drawing repeats together saves. */
export function repeatedDraws(entries: Iterable<Entry>, skip: ReadonlySet<THREE.Object3D>): number {
  return grouped(entries, skip).reduce((sum, group) => sum + group.length - 1, 0);
}

/** One instanced mesh for every set of alike meshes. World matrices must be current. */
export function repeatGroups(
  entries: Iterable<Entry>,
  skip: ReadonlySet<THREE.Object3D>,
): RepeatGroup[] {
  return grouped(entries, skip).map((meshes) => {
    const first = meshes[0];
    const instances = new THREE.InstancedMesh(first.geometry, first.material as THREE.Material, meshes.length);
    instances.name = `Repeated.${first.name}`;
    meshes.forEach((mesh, i) => instances.setMatrixAt(i, mesh.matrixWorld));
    instances.instanceMatrix.needsUpdate = true;
    instances.computeBoundingSphere();
    instances.matrixAutoUpdate = false;
    return { instances, meshes };
  });
}

/** Free the instance buffers. The geometry and material are the model's own. */
export function disposeRepeats(groups: readonly RepeatGroup[]): void {
  for (const { instances } of groups) instances.dispose();
}
