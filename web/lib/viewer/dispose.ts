import * as THREE from "three";

function disposeMaterial(material: THREE.Material): void {
  for (const value of Object.values(material)) {
    // Every map on a material is a Texture, whatever the slot is called;
    // enumerating beats maintaining a list that a three.js release will outgrow.
    if (value instanceof THREE.Texture) value.dispose();
  }
  material.dispose();
}

/** Scenes already released: see `disposeScene`. */
const released = new WeakSet<THREE.Object3D>();

/**
 * Release every GPU resource the model holds. Safe to call again.
 *
 * Three's geometries, materials and textures shrug off a second `dispose()`. A
 * `BatchedMesh` does not: it drops its textures and then reads them, and an
 * exception while React is unmounting takes the whole app down.
 */
export function disposeScene(root: THREE.Object3D): void {
  if (released.has(root)) return;
  released.add(root);
  root.traverse((object) => {
    const mesh = object as Partial<THREE.Mesh>;
    mesh.geometry?.dispose();
    // A batch also holds its matrices, in textures of its own.
    if ((object as THREE.BatchedMesh).isBatchedMesh) (object as THREE.BatchedMesh).dispose();

    const material = mesh.material;
    if (Array.isArray(material)) material.forEach(disposeMaterial);
    else if (material) disposeMaterial(material);
  });
}
