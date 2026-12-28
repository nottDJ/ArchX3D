/**
 * ArchX3D — Collision body
 * ========================
 * The capsule-versus-BVH solver the walk camera uses to stand on floors and stop
 * at walls. See `components/viewer/CollisionManager.tsx` for why a BVH and a
 * capsule rather than raycasts.
 *
 * Lives here, apart from the React hook that owns its lifetime, for the same
 * reason the rest of `lib/viewer` does: it is plain three.js with no React, so
 * it can be exercised in Node against real geometry. The walk-mode black screen
 * (G5) was a camera falling through a void the solver was never asked about;
 * the regression tests for it drive this class directly.
 */

import * as THREE from "three";
import { MeshBVH, StaticGeometryGenerator } from "three-mesh-bvh";

import type { RoomInfo } from "../../types/viewer";
import { datumOf } from "./bounds";
import { subStepCount } from "./movement";

// ---------------------------------------------------------------------------
// Tuning
// ---------------------------------------------------------------------------

export const CAPSULE = {
  /**
   * Half the camera's body width. A shade under a door's half-width so the
   * viewer fits through a 0.8 m doorway without brushing both jambs, and wide
   * enough that a wall of any realistic thickness cannot be crossed in one
   * sub-step.
   */
  radius: 0.28,
  /** Highest step the camera walks over rather than into — a stair tread. */
  stepHeight: 0.35,
} as const;

export interface ResolveOptions {
  /** Eye height above the feet, metres. */
  readonly height: number;
  /** Whether gravity and ground contact apply. */
  readonly gravity: boolean;
}

/**
 * Solid things that come and go: closed doors and windows. `Openings` is the
 * one implementation.
 *
 * Apart from the merged mesh because rebuilding that for a door takes tens of
 * milliseconds on a large building, on every toggle.
 */
export interface MovingSolids {
  /** Push a body out of whatever is shut; returns how many things did. */
  pushOut(segment: THREE.Line3, radius: number): number;
  /** The radius a body may have here, at most `radius`. */
  radiusAt(eye: THREE.Vector3, radius: number): number;
  /** Distance to the first shut thing along a ray, or `null` within `reach`. */
  raycastSolid(ray: THREE.Ray, reach: number): number | null;
}

export interface ResolveResult {
  readonly grounded: boolean;
  /** True when the solver actually pushed the camera out of something. */
  readonly collided: boolean;
}

// ---------------------------------------------------------------------------
// Collider
// ---------------------------------------------------------------------------

/** Part of the building at a height of its own. */
export interface ColliderSection {
  readonly geometry: THREE.BufferGeometry;
  readonly bvh: MeshBVH;
  /** Metres the geometry stands above where it was measured. */
  readonly lift: number;
}

/**
 * A merged, BVH-accelerated collision body for one model.
 *
 * Usually one tree. A building whose floors repeat has one per *distinct*
 * floor: the nine storeys of a typical plan are the same walls nine times over,
 * so they are the same tree, asked at nine heights. Building the trees and
 * keeping them then costs what the drawn plans cost, whatever the height.
 *
 * All scratch objects are instance fields rather than locals: `resolve` runs up
 * to six times per frame at 144 Hz, and allocating a dozen vectors each time
 * hands the garbage collector ~10,000 objects a second, which shows up as
 * periodic stutter — precisely the "camera jitter" this has to avoid.
 */
export class Collider {
  /** Lowest first. Several may share one tree. */
  readonly sections: readonly ColliderSection[];
  /** The first section's own triangles, for the debug view. */
  readonly geometry: THREE.BufferGeometry;
  /** Triangles held in memory: a repeated floor counts once. */
  readonly triangleCount: number;

  private readonly segment = new THREE.Line3();
  private readonly startBefore = new THREE.Vector3();
  private readonly box = new THREE.Box3();
  /** World bounds of each section, to pass over the floors nobody is on. */
  private readonly extents: readonly THREE.Box3[];
  private readonly triPoint = new THREE.Vector3();
  private readonly capsulePoint = new THREE.Vector3();
  private readonly direction = new THREE.Vector3();
  private readonly delta = new THREE.Vector3();

  constructor(
    solids: THREE.BufferGeometry | ReadonlyArray<{ geometry: THREE.BufferGeometry; lift: number }>,
    private readonly moving: MovingSolids | null = null,
  ) {
    const parts = Array.isArray(solids)
      ? (solids as ReadonlyArray<{ geometry: THREE.BufferGeometry; lift: number }>)
      : [{ geometry: solids as THREE.BufferGeometry, lift: 0 }];
    const trees = new Map<THREE.BufferGeometry, MeshBVH>();
    let triangles = 0;
    this.sections = parts.map(({ geometry, lift }) => {
      let bvh = trees.get(geometry);
      if (!bvh) {
        bvh = new MeshBVH(geometry);
        trees.set(geometry, bvh);
        triangles += drawnCount(geometry);
      }
      return { geometry, bvh, lift };
    });
    this.extents = this.sections.map(({ bvh, lift }) =>
      bvh.getBoundingBox(new THREE.Box3()).translate(new THREE.Vector3(0, lift, 0)),
    );
    this.geometry = this.sections[0].geometry;
    this.triangleCount = triangles;
  }

  dispose(): void {
    for (const { geometry } of this.sections) geometry.dispose();
  }

  /**
   * Advance the camera by one frame, resolving collisions.
   *
   * Mutates `eye` and `velocity` in place. Long moves are split into sub-steps
   * so a running camera cannot tunnel through a wall between two frames.
   */
  resolve(
    eye: THREE.Vector3,
    velocity: THREE.Vector3,
    dt: number,
    options: ResolveOptions,
  ): ResolveResult {
    const steps = subStepCount(dt, velocity.length());
    const stepDt = dt / steps;

    let grounded = false;
    let collided = false;

    for (let i = 0; i < steps; i += 1) {
      const result = this.step(eye, velocity, stepDt, options);
      grounded = grounded || result.grounded;
      collided = collided || result.collided;
    }

    return { grounded, collided };
  }

  private step(
    eye: THREE.Vector3,
    velocity: THREE.Vector3,
    dt: number,
    options: ResolveOptions,
  ): ResolveResult {
    const radius = this.moving?.radiusAt(eye, CAPSULE.radius) ?? CAPSULE.radius;
    const height = Math.max(options.height, radius * 2 + 0.05);

    eye.addScaledVector(velocity, dt);

    this.segment.start.set(eye.x, eye.y - radius, eye.z);
    this.segment.end.set(eye.x, eye.y - height + radius, eye.z);
    this.startBefore.copy(this.segment.start);

    // The capsule's world bounds, used to reject whole BVH subtrees at once.
    this.box.makeEmpty();
    this.box.expandByPoint(this.segment.start);
    this.box.expandByPoint(this.segment.end);
    this.box.min.addScalar(-radius);
    this.box.max.addScalar(radius);

    let hits = 0;

    for (let i = 0; i < this.sections.length; i += 1) {
      if (!this.extents[i].intersectsBox(this.box)) continue;
      const { bvh, lift } = this.sections[i];
      // The body goes down to the section, not the section up to the body.
      this.shift(-lift);
      bvh.shapecast({
        intersectsBounds: (box) => box.intersectsBox(this.box),
        intersectsTriangle: (triangle) => {
          const distance = triangle.closestPointToSegment(
            this.segment,
            this.triPoint,
            this.capsulePoint,
          );

          if (distance < radius) {
            const depth = radius - distance;
            this.direction.copy(this.capsulePoint).sub(this.triPoint);

            // A capsule centre lying exactly on a face gives a zero-length
            // direction, and normalising it yields NaN — which propagates into
            // the camera matrix and blanks the screen. Skip: the next sub-step
            // has moved off the degenerate point.
            if (this.direction.lengthSq() < 1e-12) return;

            this.direction.normalize();
            this.segment.start.addScaledVector(this.direction, depth);
            this.segment.end.addScaledVector(this.direction, depth);
            hits += 1;
          }
        },
      });
      this.shift(lift);
    }

    hits += this.moving?.pushOut(this.segment, radius) ?? 0;

    this.delta.subVectors(this.segment.start, this.startBefore);

    // Being pushed up by more than gravity could have pulled us down this frame
    // means we are standing on something rather than brushing past it.
    const grounded =
      options.gravity && this.delta.y > Math.abs(dt * velocity.y * 0.25);

    eye.set(
      this.segment.start.x,
      this.segment.start.y + radius,
      this.segment.start.z,
    );

    if (grounded) {
      velocity.y = 0;
    } else if (hits > 0 && this.delta.lengthSq() > 1e-12) {
      // Cancel only the velocity heading into the surface. Keeping the
      // tangential part is what lets the camera slide along a wall instead of
      // stopping dead against it.
      this.delta.normalize();
      velocity.addScaledVector(this.delta, -this.delta.dot(velocity));
    }

    return { grounded, collided: hits > 0 };
  }

  /** Raise the body being solved, and the box around it. */
  private shift(by: number): void {
    if (by === 0) return;
    this.segment.start.y += by;
    this.segment.end.y += by;
    this.box.min.y += by;
    this.box.max.y += by;
  }

  /** Distance to the nearest fixed surface along a ray, or `null` within `reach`. */
  private firstHit(ray: THREE.Ray, side: THREE.Side, reach: number): number | null {
    let nearest: number | null = null;
    const height = ray.origin.y;
    for (let i = 0; i < this.sections.length; i += 1) {
      if (this.sections.length > 1 && !ray.intersectsBox(this.extents[i])) continue;
      const { bvh, lift } = this.sections[i];
      ray.origin.y = height - lift;
      const hit = bvh.raycastFirst(ray, side, 0, nearest ?? reach);
      if (hit && hit.distance <= (nearest ?? reach)) nearest = hit.distance;
      ray.origin.y = height;
    }
    return nearest;
  }

  /**
   * Nearest solid point below a plan position, or `null` over a void.
   *
   * Used to drop the camera onto the floor when entering walk mode, so a saved
   * eye height from a different model does not leave you inside a slab.
   */
  groundBelow(x: number, z: number, from: number, maxDrop = 40): number | null {
    const ray = new THREE.Ray(new THREE.Vector3(x, from, z), new THREE.Vector3(0, -1, 0));
    // `near`/`far` must reach `raycastFirst` itself. This used to build
    // a `Raycaster` with them and hand over only its `.ray`, so `maxDrop` was
    // silently infinite and "the floor below" could be any surface under the
    // building — which is how a spawn over a void looked supported.
    const drop = this.firstHit(ray, THREE.FrontSide, maxDrop);
    return drop === null ? null : from - drop;
  }

  /**
   * Open distance from a point along a horizontal direction, capped at `reach`.
   *
   * Both sides count: a wall is in the way whichever way its faces were wound,
   * and a single-sided panel seen from behind is still a panel.
   */
  clearance(x: number, y: number, z: number, dx: number, dz: number, reach: number): number {
    const direction = new THREE.Vector3(dx, 0, dz);
    if (direction.lengthSq() < 1e-12 || !(reach > 0)) return 0;
    const ray = new THREE.Ray(new THREE.Vector3(x, y, z), direction.normalize());
    const open = this.firstHit(ray, THREE.DoubleSide, reach) ?? reach;
    return this.moving?.raycastSolid(ray, open) ?? open;
  }

  /** Whether the fixed building is in the way before `distance` along a ray. */
  blocks(ray: THREE.Ray, distance: number): boolean {
    return distance > 0 && this.firstHit(ray, THREE.DoubleSide, distance) !== null;
  }
}

// ---------------------------------------------------------------------------
// Construction
// ---------------------------------------------------------------------------

/**
 * Merge the model's collidable meshes into one BVH.
 *
 * `StaticGeometryGenerator` bakes each mesh's world transform into the merged
 * geometry, so the result is in world space and needs no matrix at test time.
 * Only positions are kept — normals, UVs and colours are several times the data
 * and collision never reads them.
 *
 * Returns `null` when there is nothing to collide with, which is a real case:
 * a model in Furniture-only view, or a GLB whose meshes all failed to classify
 * as structure. The caller falls back to free movement rather than trapping the
 * user at the origin.
 *
 * `terrain`, when given, is ground to stand on around the building. The model
 * is a building and nothing else: outside its slab there is no geometry, so
 * walking out of any exterior door — or through a wall the drawing leaves open
 * — was a step into a void. Gravity took the camera, the fall-out guard put it
 * back at the spawn, and from the user's side the front door teleported them
 * to the living room. A flat sheet at the level of the lowest floor makes the
 * outside a place: a step down from the slab, and then ground.
 */
/** Flat ground around the model: its height, and the square it covers. */
export interface Terrain {
  /** World height of the ground surface. */
  readonly y: number;
  /** Centre of the square in plan, as world `[x, z]`. */
  readonly centre: readonly [number, number];
  /** Half the square's side, in metres. */
  readonly halfSize: number;
  /** Where a basement is dug, as plan `[x0, y0, x1, y1]`: no ground there. */
  readonly pit?: readonly [number, number, number, number];
}

/**
 * The ground a model stands on: level with its lowest geometry — the underside
 * of the ground slab, so the slab reads as a step up — and wide enough that
 * nobody walks off the edge of it by accident.
 */
export function terrainFor(bounds: {
  readonly min: readonly [number, number, number];
  readonly max: readonly [number, number, number];
}, rooms: readonly Pick<RoomInfo, "elevation" | "bounds_min" | "bounds_max">[] = []): Terrain {
  const below = rooms.filter((room) => room.elevation < -0.75);
  const width = bounds.max[0] - bounds.min[0];
  const depth = bounds.max[2] - bounds.min[2];
  return {
    y: datumOf(bounds, rooms),
    centre: [(bounds.min[0] + bounds.max[0]) / 2, (bounds.min[2] + bounds.max[2]) / 2],
    halfSize: Math.max(60, Math.max(width, depth) * 4),
    ...(below.length > 0 && {
      pit: [
        Math.min(...below.map((r) => r.bounds_min[0])) - 0.3,
        Math.min(...below.map((r) => r.bounds_min[1])) - 0.3,
        Math.max(...below.map((r) => r.bounds_max[0])) + 0.3,
        Math.max(...below.map((r) => r.bounds_max[1])) + 0.3,
      ] as const,
    }),
  };
}

/** The ground as a surface facing up, for walking on and for drawing. */
export function terrainGeometry(terrain: Terrain): THREE.BufferGeometry {
  const { centre: [x, z], halfSize: half, pit } = terrain;
  const shape = new THREE.Shape();
  // Drawn in plan, with y up the page, and laid flat.
  shape.setFromPoints([[-1, -1], [1, -1], [1, 1], [-1, 1]].map(
    ([a, b]) => new THREE.Vector2(x + a * half, -z + b * half)));
  if (pit) {
    const [x0, y0, x1, y1] = pit;
    shape.holes.push(new THREE.Path().setFromPoints(
      [[x0, y0], [x0, y1], [x1, y1], [x1, y0]].map(([a, b]) => new THREE.Vector2(a, b))));
  }
  const geometry = new THREE.ShapeGeometry(shape);
  geometry.rotateX(-Math.PI / 2);
  geometry.translate(0, terrain.y, 0);
  return geometry;
}

export function buildCollider(
  meshes: readonly THREE.Mesh[],
  terrain: Terrain | null = null,
  moving: MovingSolids | null = null,
  floorOf: ((mesh: THREE.Mesh) => number | undefined) | null = null,
): Collider | null {
  const usable = meshes.filter(
    (mesh) => mesh.geometry && mesh.geometry.getAttribute("position"),
  );
  if (usable.length === 0) return null;

  try {
    const { distinct, alone } = byDistinctFloor(usable, floorOf);
    const parts: Array<{ geometry: THREE.BufferGeometry; lift: number }> = [];
    for (const { solids, lifts } of distinct) {
      const geometry = mergeSolids(solids);
      if (geometry) for (const lift of lifts) parts.push({ geometry, lift });
    }

    const solids: THREE.Mesh[] = [...alone];
    let ground: THREE.BufferGeometry | null = null;
    if (terrain && Number.isFinite(terrain.y) && terrain.halfSize > 0) {
      ground = terrainGeometry(terrain);
      solids.push(new THREE.Mesh(ground));
    }
    const rest = solids.length > 0 ? mergeSolids(solids) : null;
    ground?.dispose();
    if (rest) parts.unshift({ geometry: rest, lift: 0 });

    return parts.length > 0 ? new Collider(parts, moving) : null;
  } catch {
    // A malformed mesh — mismatched attributes, a zero-length index — must not
    // cost the user the whole viewer. Walk mode falls back to no collision.
    return null;
  }
}

function mergeSolids(meshes: THREE.Mesh[]): THREE.BufferGeometry | null {
  const generator = new StaticGeometryGenerator(meshes);
  generator.attributes = ["position"];
  generator.useGroups = false;
  const merged = generator.generate();
  return merged.getAttribute("position") ? merged : null;
}

function drawnCount(geometry: THREE.BufferGeometry): number {
  if (geometry.index) return geometry.index.count / 3;
  return (geometry.getAttribute("position")?.count ?? 0) / 3;
}

/**
 * Floors made of the same meshes in the same places, one over another.
 *
 * Compared by the geometry objects themselves, which storeys that repeat a plan
 * share in the file, and by where each stands: a floor that is turned, shifted
 * or furnished with one more wall is a floor of its own. `alone` is everything
 * that repeats nothing, merged as one body as it always was.
 */
function byDistinctFloor(
  meshes: readonly THREE.Mesh[],
  floorOf: ((mesh: THREE.Mesh) => number | undefined) | null,
): { distinct: Array<{ solids: THREE.Mesh[]; lifts: number[] }>; alone: THREE.Mesh[] } {
  const floors = new Map<number, THREE.Mesh[]>();
  const alone: THREE.Mesh[] = [];
  for (const mesh of meshes) {
    const floor = floorOf?.(mesh);
    if (floor === undefined) alone.push(mesh);
    else if (floors.has(floor)) floors.get(floor)!.push(mesh);
    else floors.set(floor, [mesh]);
  }

  const kinds = new Map<string, Array<{ solids: THREE.Mesh[]; height: number }>>();
  for (const solids of floors.values()) {
    for (const mesh of solids) mesh.updateWorldMatrix(true, false);
    const height = Math.min(...solids.map((mesh) => mesh.matrixWorld.elements[13]));
    const shape = solids
      .map(({ geometry, matrixWorld: { elements } }) =>
        [
          geometry.uuid,
          ...elements.map((value, i) => Math.round((i === 13 ? value - height : value) * 1e4)),
        ].join(),
      )
      .sort()
      .join(";");
    const like = kinds.get(shape);
    if (like) like.push({ solids, height });
    else kinds.set(shape, [{ solids, height }]);
  }

  const distinct: Array<{ solids: THREE.Mesh[]; lifts: number[] }> = [];
  for (const like of kinds.values()) {
    if (like.length === 1) alone.push(...like[0].solids);
    else {
      distinct.push({
        solids: like[0].solids,
        lifts: like.map(({ height }) => height - like[0].height),
      });
    }
  }
  return { distinct, alone };
}
