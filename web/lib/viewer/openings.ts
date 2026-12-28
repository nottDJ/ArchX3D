/**
 * ArchX3D — Doors and windows that move
 * =====================================
 * Finds the moving leaves in a GLB, poses them, and says what they block.
 *
 * What the file says
 * ------------------
 * The generator gives every moving leaf its own node, closed, with its origin
 * on the hinge line at the foot of the leaf, local +X running to the free edge
 * and local +Y up. The node's `extras` say how it moves:
 *
 *     archx3d_part     door_leaf | window_sash
 *     archx3d_opening  the opening it belongs to; a double door's leaves share it
 *     archx3d_motion   swing     archx3d_open_angle  degrees about local +Y
 *                      slide     archx3d_slide_m     metres along local +X
 *                      overhead  archx3d_lift_m      the leaf's height, metres
 *                                archx3d_tilt_deg    degrees about local +X
 *
 * A file from before this has one merged door mesh and none of the above. It
 * yields no openings, and everything here then does nothing at all.
 *
 * Pose
 * ----
 * The motion is composed with the node's rest transform, never written over it:
 * a leaf in an angled wall rests at that wall's angle, and "open by 90°" means
 * from there. Rest is captured once and every pose computed from it, so no
 * number of openings and closings can make a door drift.
 *
 * What a leaf blocks
 * ------------------
 * A closed leaf is solid: a wall with a door in it is a wall. One that is open,
 * or most of the way there, blocks nothing — an open door standing in a narrow
 * corridor would otherwise seal it, and a room must never become unreachable
 * because of how a door was left. Between the two, one rule keeps a walker from
 * ever being shoved or trapped: **a leaf becomes solid only when nobody is
 * standing where it closes.** Until then it waits, still open.
 *
 * Leaves are kept out of the merged collision mesh. Each is one box, tested
 * directly, so opening a door changes a flag instead of rebuilding a tree.
 */

import * as THREE from "three";

import type { RoomInfo } from "../../types/viewer";
import { floorAt, floorsOf, type Floor } from "./floors";
import { roomAt } from "./manifest";

// ---------------------------------------------------------------------------
// Tuning
// ---------------------------------------------------------------------------

/** Seconds for a full opening or closing. */
export const OPENING_SECONDS = 0.7;

/** Below this much open, a leaf still blocks the way. */
const SOLID_BELOW = 0.35;

/** Space beyond the walker's body wanted before a leaf may close, metres. */
const CLOSING_MARGIN = 0.02;

/** Least walker radius a narrow doorway can ask for, metres. */
const NARROWEST = 0.18;

/** How far either side of a leaf its doorway reaches: the depth of a thick wall and a body. */
const DOORWAY_DEPTH = 0.75;

// ---------------------------------------------------------------------------
// Reading the file
// ---------------------------------------------------------------------------

export type OpeningPart = "door_leaf" | "window_sash";

/** How far a leaf goes, in radians or metres. */
export interface LeafMotion {
  readonly kind: "swing" | "slide" | "overhead";
  readonly amount: number;
  /**
   * Overhead: radians about local +X, the sign taking the top edge indoors.
   * Zero lifts the leaf straight up.
   */
  readonly tilt?: number;
}

type Extras = Readonly<Record<string, unknown>>;

function finite(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** Whether a node is a moving leaf, and of what. */
export function leafPart(extras: Extras): OpeningPart | null {
  const part = extras.archx3d_part;
  return part === "door_leaf" || part === "window_sash" ? part : null;
}

/** How a leaf moves, or `null` when the file does not say: it then stays shut. */
export function readMotion(extras: Extras): LeafMotion | null {
  switch (extras.archx3d_motion) {
    case "swing": {
      const degrees = finite(extras.archx3d_open_angle);
      return degrees ? { kind: "swing", amount: (degrees * Math.PI) / 180 } : null;
    }
    case "slide": {
      const metres = finite(extras.archx3d_slide_m);
      return metres ? { kind: "slide", amount: metres } : null;
    }
    case "overhead": {
      const metres = finite(extras.archx3d_lift_m);
      const tilt = ((finite(extras.archx3d_tilt_deg) ?? 0) * Math.PI) / 180;
      return metres ? { kind: "overhead", amount: metres, tilt } : null;
    }
    default:
      return null;
  }
}

/** Building, storey and opening: ids may repeat between storeys. */
export function openingKey(extras: Extras, fallback: string): string {
  const id = extras.archx3d_opening;
  return [
    extras.archx3d_building ?? "",
    extras.archx3d_level ?? "",
    id === undefined || id === null || id === "" ? fallback : id,
  ].join("|");
}

// ---------------------------------------------------------------------------
// Pose
// ---------------------------------------------------------------------------

const UP = new THREE.Vector3(0, 1, 0);
const ALONG = new THREE.Vector3(1, 0, 0);

/** Where a leaf is when `open` of the way (0 closed, 1 open), in its parent's space. */
export function leafPose(
  restPosition: THREE.Vector3,
  restQuaternion: THREE.Quaternion,
  motion: LeafMotion,
  open: number,
  position: THREE.Vector3,
  quaternion: THREE.Quaternion,
): void {
  position.copy(restPosition);
  quaternion.copy(restQuaternion);
  if (open === 0) return;
  const amount = motion.amount * open;
  if (motion.kind === "swing") {
    quaternion.multiply(_turn.setFromAxisAngle(UP, amount));
    return;
  }
  if (motion.kind === "slide") {
    _offset.set(amount, 0, 0);
  } else if (motion.tilt) {
    // Up and over: as the leaf tips, its foot rises by what its height loses,
    // so the top edge stays at the head and never meets the floor above.
    const tilt = motion.tilt * open;
    quaternion.multiply(_turn.setFromAxisAngle(ALONG, tilt));
    _offset.set(0, motion.amount * (1 - Math.cos(tilt)), 0);
  } else {
    _offset.set(0, amount, 0);
  }
  position.add(_offset.applyQuaternion(restQuaternion));
}

const _turn = new THREE.Quaternion();
const _offset = new THREE.Vector3();

/** Starts and stops gently. */
export function ease(t: number): number {
  return t * t * (3 - 2 * t);
}

// ---------------------------------------------------------------------------
// Leaf
// ---------------------------------------------------------------------------

const _matrix = new THREE.Matrix4();
const _scale = new THREE.Vector3();
const _partBox = new THREE.Box3();
const _start = new THREE.Vector3();
const _end = new THREE.Vector3();
const _push = new THREE.Vector3();
const _ray = new THREE.Ray();
const _hit = new THREE.Vector3();

/** One moving leaf. Its box is in metres in its own frame, whatever its scale. */
export class Leaf {
  readonly parts: readonly THREE.Mesh[];
  /** The slab: as wide and tall as everything on the leaf, as thick as its panel. */
  readonly box = new THREE.Box3();
  /** World to leaf, where it is now. */
  readonly toLeaf = new THREE.Matrix4();
  /** World to leaf and back, when closed. */
  readonly toClosed = new THREE.Matrix4();
  readonly fromClosed = new THREE.Matrix4();
  /** Middle of the closed slab, and the radius that holds it. */
  readonly centre = new THREE.Vector3();
  readonly reach: number;

  private readonly restPosition: THREE.Vector3;
  private readonly restQuaternion: THREE.Quaternion;
  private readonly frame = new THREE.Matrix4();

  constructor(
    readonly node: THREE.Object3D,
    readonly motion: LeafMotion,
  ) {
    this.restPosition = node.position.clone();
    this.restQuaternion = node.quaternion.clone();

    const parts: THREE.Mesh[] = [];
    node.traverse((object) => {
      if ((object as THREE.Mesh).isMesh) parts.push(object as THREE.Mesh);
    });
    this.parts = parts;

    this.readFrame();
    this.toClosed.copy(this.toLeaf);
    this.fromClosed.copy(this.frame);
    this.measure();
    this.box.getCenter(this.centre).applyMatrix4(this.fromClosed);
    this.reach = this.box.getSize(_scale).length() / 2;
  }

  get width(): number {
    return this.box.max.x - this.box.min.x;
  }

  /** At least as far as any point of the leaf travels, for bounds that hold it at any pose. */
  get travel(): number {
    const { kind, amount } = this.motion;
    if (kind === "swing") return this.width * 2;
    return kind === "overhead" ? Math.abs(amount) * 1.5 : Math.abs(amount);
  }

  pose(open: number): void {
    const { node } = this;
    leafPose(this.restPosition, this.restQuaternion, this.motion, open, node.position, node.quaternion);
    node.updateMatrix();
    node.updateWorldMatrix(false, true);
    this.readFrame();
  }

  /** The node's world placement without its scale, so distances stay in metres. */
  private readFrame(): void {
    this.node.matrixWorld.decompose(_start, _turn, _scale);
    this.frame.compose(_start, _turn, _push.set(1, 1, 1));
    this.toLeaf.copy(this.frame).invert();
  }

  private measure(): void {
    let largest = 0;
    let near = 0;
    let far = 0;
    for (const mesh of this.parts) {
      const position = mesh.geometry?.getAttribute("position");
      if (!position) continue;
      if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox();
      _matrix.multiplyMatrices(this.toLeaf, mesh.matrixWorld);
      _partBox.copy(mesh.geometry.boundingBox!).applyMatrix4(_matrix);
      this.box.union(_partBox);
      // A handle sticks out of a door; the panel is what stops you.
      const area = (_partBox.max.x - _partBox.min.x) * (_partBox.max.y - _partBox.min.y);
      if (area > largest) {
        largest = area;
        near = _partBox.min.z;
        far = _partBox.max.z;
      }
    }
    this.box.min.z = near;
    this.box.max.z = far;
  }

  /**
   * Vector from the closed slab to an upright body's axis, in the leaf's frame,
   * into `out`. Its length is the clear distance; zero with the axis inside.
   */
  private separation(top: THREE.Vector3, bottom: THREE.Vector3, out: THREE.Vector3): number {
    const a = _start.copy(top).applyMatrix4(this.toClosed);
    const b = _end.copy(bottom).applyMatrix4(this.toClosed);
    const { min, max } = this.box;
    const low = Math.min(a.y, b.y);
    const high = Math.max(a.y, b.y);
    out.set(
      a.x < min.x ? a.x - min.x : a.x > max.x ? a.x - max.x : 0,
      low > max.y ? low - max.y : high < min.y ? high - min.y : 0,
      a.z < min.z ? a.z - min.z : a.z > max.z ? a.z - max.z : 0,
    );
    return out.length();
  }

  /** Clear distance from the closed slab to a body's axis; `limit` or more is "far". */
  distance(top: THREE.Vector3, bottom: THREE.Vector3, limit: number): number {
    const span = this.reach + limit;
    // Height too: in a tower the same door stands over itself on every floor.
    if (
      Math.abs(top.x - this.centre.x) > span ||
      Math.abs(top.z - this.centre.z) > span ||
      Math.min(top.y, bottom.y) - this.centre.y > span ||
      this.centre.y - Math.max(top.y, bottom.y) > span
    ) {
      return Infinity;
    }
    return this.separation(top, bottom, _push);
  }

  /** Move a body out of the closed slab. True when it had to. */
  pushOut(segment: THREE.Line3, radius: number): boolean {
    const distance = this.distance(segment.start, segment.end, radius);
    // Zero is the axis inside the leaf, which has no way out to prefer. The
    // waiting rule keeps it from happening; see `Openings.tick`.
    if (distance >= radius || distance < 1e-6) return false;
    _push.transformDirection(this.fromClosed).multiplyScalar(radius - distance);
    segment.start.add(_push);
    segment.end.add(_push);
    return true;
  }

  /** Distance along a world ray to this leaf, or `null`. */
  hit(ray: THREE.Ray, where: "now" | "closed"): number | null {
    _ray.copy(ray).applyMatrix4(where === "now" ? this.toLeaf : this.toClosed);
    // From inside the box there is no near face to point at.
    if (this.box.containsPoint(_ray.origin)) return null;
    const point = _ray.intersectBox(this.box, _hit);
    return point ? point.distanceTo(_ray.origin) : null;
  }
}

// ---------------------------------------------------------------------------
// Opening
// ---------------------------------------------------------------------------

/** One door or window: one leaf, or the two of a double door moving as one. */
export class Opening {
  /** What it has been asked to be. */
  open = false;
  /** Asked to close, and holding because someone is in the doorway. */
  waiting = false;
  /** Whether its leaves stop a walker now. */
  solid = true;
  /** 0 closed, 1 open. */
  progress = 0;

  private from = 0;
  private elapsed = 0;

  constructor(
    readonly key: string,
    readonly part: OpeningPart,
    readonly leaves: readonly Leaf[],
    /** The file says the drawing did not show how it opens. */
    readonly assumed: boolean,
  ) {}

  get width(): number {
    return this.leaves.reduce((sum, leaf) => sum + leaf.width, 0);
  }

  get moving(): boolean {
    return this.progress !== (this.open ? 1 : 0);
  }

  ask(open: boolean): boolean {
    if (this.open === open) return false;
    this.open = open;
    this.waiting = false;
    this.from = this.progress;
    this.elapsed = 0;
    return true;
  }

  advance(dt: number): void {
    const target = this.open ? 1 : 0;
    // A door turned back half way takes half as long, not the full time again.
    const duration = OPENING_SECONDS * Math.max(0.3, Math.abs(target - this.from));
    this.elapsed += dt;
    const t = Math.min(1, this.elapsed / duration);
    this.progress = t >= 1 ? target : this.from + (target - this.from) * ease(t);
    for (const leaf of this.leaves) leaf.pose(this.progress);
  }

  /** Clear distance from where it closes to a body's axis. */
  distance(top: THREE.Vector3, bottom: THREE.Vector3, limit: number): number {
    let nearest = Infinity;
    for (const leaf of this.leaves) {
      nearest = Math.min(nearest, leaf.distance(top, bottom, limit));
    }
    return nearest;
  }
}

// ---------------------------------------------------------------------------
// All of them
// ---------------------------------------------------------------------------

/** The walker's body: the middle of the head sphere, of the foot sphere, and their radius. */
export interface Body {
  readonly top: THREE.Vector3;
  readonly bottom: THREE.Vector3;
  readonly radius: number;
}

export interface Pick {
  readonly opening: Opening;
  readonly distance: number;
}

export class Openings {
  /** Bumped whenever something a control shows has changed. */
  private version = 0;
  private readonly listeners = new Set<() => void>();
  /** Called after an opening's leaves have been posed; see `openingBatches.ts`. */
  onPosed: ((opening: Opening) => void) | null = null;
  /** Whether an opening is drawn: one on a hidden floor cannot be pointed at. */
  shown: (opening: Opening) => boolean = () => true;

  constructor(readonly list: readonly Opening[]) {}

  // -- For React: `useSyncExternalStore(openings.subscribe, openings.getVersion)`
  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };
  readonly getVersion = (): number => this.version;

  private changed(): void {
    this.version += 1;
    for (const listener of this.listeners) listener();
  }

  get openCount(): number {
    return this.list.reduce((count, opening) => count + (opening.open ? 1 : 0), 0);
  }

  toggle(opening: Opening): void {
    opening.ask(!opening.open);
    this.changed();
  }

  setAll(open: boolean): void {
    let any = false;
    for (const opening of this.list) any = opening.ask(open) || any;
    if (any) this.changed();
  }

  /**
   * Move everything on by `dt` seconds. True while another frame is needed.
   *
   * `body` is the walker, or `null` when nobody is on foot. `dt` of `Infinity`
   * goes straight to the end, for a user who asked for less motion.
   */
  tick(dt: number, body: Body | null): boolean {
    let active = false;
    let changed = false;

    for (const opening of this.list) {
      const clear = body
        ? opening.distance(body.top, body.bottom, body.radius + CLOSING_MARGIN) - body.radius
        : Infinity;

      if (opening.moving) {
        // Closing on someone: hold where it is until they have stepped away.
        const waiting = !opening.open && !opening.solid && clear < CLOSING_MARGIN;
        if (waiting !== opening.waiting) {
          opening.waiting = waiting;
          changed = true;
        }
        if (!waiting) {
          opening.advance(dt);
          this.onPosed?.(opening);
          active = active || opening.moving;
        }
      }

      if (opening.solid) {
        // Deep inside a closed leaf can only mean the walker was put there: a
        // remembered position in a doorway, or a flight to a room. Let them out.
        const inside = body !== null && clear < -body.radius / 2;
        if (opening.progress > SOLID_BELOW || inside) opening.solid = false;
      } else if (opening.progress <= SOLID_BELOW && !opening.open && clear >= CLOSING_MARGIN) {
        opening.solid = true;
      }
    }

    if (changed) this.changed();
    return active;
  }

  // -- Collision; see `Collider` ---------------------------------------------

  /** Push a body out of every leaf that is shut. */
  pushOut(segment: THREE.Line3, radius: number): number {
    let hits = 0;
    for (const opening of this.list) {
      if (!opening.solid) continue;
      for (const leaf of opening.leaves) if (leaf.pushOut(segment, radius)) hits += 1;
    }
    return hits;
  }

  /**
   * How wide a body may be here. In the doorway of an open door narrower than
   * the walker, the walker turns to fit: a 0.6 m bathroom door in a frame is
   * under the body's 0.56 m, and the room behind it would be out of reach.
   */
  radiusAt(eye: THREE.Vector3, radius: number): number {
    let allowed = radius;
    for (const opening of this.list) {
      if (opening.solid || opening.part !== "door_leaf") continue;
      const fits = Math.max(NARROWEST, opening.width / 2 - 0.04);
      if (fits >= allowed) continue;
      for (const { box, centre, reach, toClosed } of opening.leaves) {
        const span = reach + DOORWAY_DEPTH;
        if (Math.abs(eye.x - centre.x) > span || Math.abs(eye.z - centre.z) > span) continue;
        const { x, y, z } = _hit.copy(eye).applyMatrix4(toClosed);
        if (
          x > box.min.x && x < box.max.x &&
          y > box.min.y && y < box.max.y + 0.5 &&
          z > box.min.z - DOORWAY_DEPTH && z < box.max.z + DOORWAY_DEPTH
        ) {
          allowed = fits;
          break;
        }
      }
    }
    return allowed;
  }

  /** Distance to the first shut leaf along a ray, or `null` within `reach`. */
  raycastSolid(ray: THREE.Ray, reach: number): number | null {
    let nearest: number | null = null;
    for (const opening of this.list) {
      if (!opening.solid) continue;
      for (const leaf of opening.leaves) {
        const distance = leaf.hit(ray, "closed");
        if (distance !== null && distance <= (nearest ?? reach)) nearest = distance;
      }
    }
    return nearest;
  }

  // -- Pointing ---------------------------------------------------------------

  /**
   * The nearest door or window a ray points at, within `reach`.
   *
   * Failing a leaf, an open one answers from its empty doorway: a sliding door
   * that has gone into its wall, or a garage door overhead, has no leaf left to
   * point at and could never be closed again. Leaves come first, so a door seen
   * through an open one can still be reached.
   *
   * `blocked` says whether something is in the way before a distance. What
   * hides the nearest hides everything behind it, so it is asked once for each.
   */
  pick(ray: THREE.Ray, reach: number, blocked: (distance: number) => boolean): Pick | null {
    for (const where of ["now", "closed"] as const) {
      let nearest: Pick | null = null;
      for (const opening of this.list) {
        if (where === "closed" && opening.progress === 0) continue;
        if (!this.shown(opening)) continue;
        for (const leaf of opening.leaves) {
          const distance = leaf.hit(ray, where);
          if (distance !== null && distance <= (nearest?.distance ?? reach)) {
            nearest = { opening, distance };
          }
        }
      }
      if (nearest && !blocked(nearest.distance)) return nearest;
    }
    return null;
  }
}

/** Every moving door and window under `root`, closed. Empty for an older file. */
export function findOpenings(root: THREE.Object3D): Openings {
  root.updateMatrixWorld(true);

  const groups = new Map<string, { part: OpeningPart; leaves: Leaf[]; assumed: boolean }>();
  const visit = (object: THREE.Object3D) => {
    const part = leafPart(object.userData);
    if (!part) {
      object.children.forEach(visit);
      return;
    }
    // A leaf that does not say how it moves stays part of the building.
    const motion = readMotion(object.userData);
    if (!motion) return;
    const leaf = new Leaf(object, motion);
    if (leaf.box.isEmpty()) return;

    const key = openingKey(object.userData, object.uuid);
    const group = groups.get(key);
    const assumed = object.userData.archx3d_motion_source === "assumed";
    if (group) group.leaves.push(leaf);
    else groups.set(key, { part, leaves: [leaf], assumed });
  };
  visit(root);

  return new Openings(
    [...groups].map(([key, { part, leaves, assumed }]) => new Opening(key, part, leaves, assumed)),
  );
}

// ---------------------------------------------------------------------------
// Names
// ---------------------------------------------------------------------------

const _side = new THREE.Vector3();

/** What to call one: its type, and the rooms it joins when the plan names them. */
export function openingName(
  opening: Opening,
  rooms: readonly RoomInfo[],
  base: number,
): { readonly type: string; readonly place: string | null } {
  const kind = opening.leaves[0].motion.kind;
  const type =
    opening.part === "window_sash"
      ? kind === "slide" ? "Sliding window" : "Window"
      : kind === "slide" ? "Sliding door"
        : kind === "overhead" ? "Overhead door"
          : opening.leaves.length > 1 ? "Double door" : "Door";

  const leaf = opening.leaves[0];
  const beside = (sign: number): string | null => {
    // Out past the wall, and a second try for a thick one.
    for (const away of [0.35, 0.7]) {
      leaf.box.getCenter(_side);
      _side.z += sign * away;
      _side.applyMatrix4(leaf.fromClosed);
      const room = roomAt(rooms, _side.x, -_side.z, _side.y - base);
      if (room) return room.name;
    }
    return null;
  };
  const sides = [beside(1), beside(-1)].filter((name): name is string => name !== null);
  const place = sides.length === 2 && sides[0] !== sides[1] ? `${sides[0]} to ${sides[1]}` : (sides[0] ?? null);
  return { type, place };
}

/** Height of the floor an opening is on, above the model's datum. */
export function openingElevation(opening: Opening): number {
  const { node, fromClosed } = opening.leaves[0];
  return finite(node.userData.archx3d_elevation) ?? fromClosed.elements[13];
}

/** Openings by storey, lowest first, each storey's in reading order of the file. */
export function openingsByStorey(
  openings: readonly Opening[],
  floors: readonly Floor[] = floorsOf([], openings.map(openingElevation)),
): Array<{ readonly label: string; readonly floor: number; readonly openings: readonly Opening[] }> {
  const bases = floors.map((floor) => floor.elevation);
  const on: Opening[][] = floors.map(() => []);
  for (const opening of openings) on[floorAt(bases, openingElevation(opening))]?.push(opening);
  return floors
    .map((floor, i) => ({ label: floor.label, floor: floor.index, openings: on[i] }))
    .filter((storey) => storey.openings.length > 0);
}

// ---------------------------------------------------------------------------
// Click or drag
// ---------------------------------------------------------------------------

/** Pixels a press may wander and still be a click. */
export const CLICK_SLOP = 5;

/**
 * Tells a click from an orbit drag, a pan or a pinch.
 *
 * Judged on the furthest the pointer got, not where it ended: a drag that
 * comes back to where it began still turned the building.
 */
export class ClickGesture {
  private start: { id: number; x: number; y: number } | null = null;
  private pressed = new Set<number>();

  down(id: number, x: number, y: number, button: number): void {
    this.pressed.add(id);
    this.start = button === 0 && this.pressed.size === 1 ? { id, x, y } : null;
  }

  move(id: number, x: number, y: number): void {
    const { start } = this;
    if (start && start.id === id && Math.hypot(x - start.x, y - start.y) > CLICK_SLOP) {
      this.start = null;
    }
  }

  /** True when this release completes a click. */
  up(id: number, x: number, y: number): boolean {
    this.move(id, x, y);
    this.pressed.delete(id);
    const clicked = this.start?.id === id;
    this.start = null;
    return clicked;
  }

  cancel(id: number): void {
    this.pressed.delete(id);
    this.start = null;
  }
}
