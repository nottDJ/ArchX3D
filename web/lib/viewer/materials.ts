/**
 * ArchX3D — Materials the viewer can afford
 * =========================================
 * Blender exports its finishes with glTF's physical extensions: transmission
 * on glass, sheen on fabric, clearcoat and anisotropy on lacquer and metal.
 * They are right for a renderer and ruinous for a walkthrough.
 *
 * Transmission is the worst. While one transmissive mesh is in view, three.js
 * draws every opaque object a second time into an off-screen target for the
 * glass to refract, and nearly every room has a window. Each other extension
 * is a separate, longer shader, run for every pixel and every lamp, and
 * compiled on first sight, which is a freeze of seconds in a new room.
 *
 * So a loaded model is reduced to standard materials: the same colours,
 * roughness and textures, with glass as plain tinted transparency. The GLB is
 * not touched; anyone who downloads it has the full finishes.
 */

import * as THREE from "three";

/** How see-through fully transmissive glass is drawn. Enough left to see a pane. */
const GLASS_OPACITY = 0.28;

/** The standard equivalent of a material; the material itself if it already is one. */
export function simplifiedMaterial(material: THREE.Material): THREE.Material {
  const physical = material as THREE.MeshPhysicalMaterial;
  if (!physical.isMeshPhysicalMaterial) return material;

  const standard = new THREE.MeshStandardMaterial();
  THREE.MeshStandardMaterial.prototype.copy.call(standard, physical);

  if (physical.transmission > 0) {
    standard.transparent = true;
    standard.opacity = Math.min(
      physical.opacity,
      1 - physical.transmission * (1 - GLASS_OPACITY),
    );
    // Two panes in line must both show, whichever is drawn first.
    standard.depthWrite = false;
  }
  return standard;
}

/** Replace every physical material under `root`, keeping shared ones shared. */
export function simplifyMaterials(root: THREE.Object3D): void {
  const replaced = new Map<THREE.Material, THREE.Material>();
  const swap = (material: THREE.Material): THREE.Material => {
    let result = replaced.get(material);
    if (!result) {
      result = simplifiedMaterial(material);
      replaced.set(material, result);
      if (result !== material) material.dispose();
    }
    return result;
  };
  root.traverse((object) => {
    const mesh = object as THREE.Mesh;
    if (!mesh.isMesh || !mesh.material) return;
    mesh.material = Array.isArray(mesh.material)
      ? mesh.material.map(swap)
      : swap(mesh.material);
  });
}
