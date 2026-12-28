/**
 * ArchX3D — Framing and coordinate maths
 * ======================================
 * Where to put the camera so a building fills the frame, where to stand when
 * entering walk mode, and the one conversion between plan metres and viewer
 * space.
 *
 * Pure number maths, no `three` import — see `classify.ts` for why.
 *
 * The conversion, stated once
 * ---------------------------
 * The scene graph, `geometry.json` and the room manifest are all in Blender's
 * plan frame: metres, +Z up, X/Y in plan. The glTF exporter rotates the scene
 * to glTF's +Y up on the way out, which maps
 *
 *     Blender (x, y, z)  ->  glTF (x, z, -y)
 *
 * so a plan point `(x, y)` at height `h` is `(x, h, -y)` in the viewer. Getting
 * this backwards mirrors the building, which is subtle enough to pass a casual
 * look — so it lives in `planToViewer` and nowhere else.
 */

export type Vec3 = readonly [number, number, number];

export interface Box {
  readonly min: Vec3;
  readonly max: Vec3;
}

// ---------------------------------------------------------------------------
// Coordinate conversion
// ---------------------------------------------------------------------------

/** Plan metres (+Z up, X/Y in plan) to viewer space (+Y up). */
export function planToViewer(x: number, y: number, height = 0): Vec3 {
  return [x, height, -y];
}

/** The inverse, for reading a viewer position back onto the plan. */
export function viewerToPlan(position: Vec3): readonly [number, number] {
  return [position[0], -position[2]];
}

// ---------------------------------------------------------------------------
// Boxes
// ---------------------------------------------------------------------------

export function boxCenter(box: Box): Vec3 {
  return [
    (box.min[0] + box.max[0]) / 2,
    (box.min[1] + box.max[1]) / 2,
    (box.min[2] + box.max[2]) / 2,
  ];
}

export function boxSize(box: Box): Vec3 {
  return [
    box.max[0] - box.min[0],
    box.max[1] - box.min[1],
    box.max[2] - box.min[2],
  ];
}

/** Radius of the sphere enclosing the box. */
export function boxRadius(box: Box): number {
  const [w, h, d] = boxSize(box);
  return Math.sqrt(w * w + h * h + d * d) / 2;
}

export function isFiniteBox(box: Box): boolean {
  return [...box.min, ...box.max].every(Number.isFinite);
}

/**
 * Is this box degenerate enough that framing it would produce nonsense?
 *
 * An empty GLB, or one whose meshes all failed to load, yields a zero-size box;
 * dividing by it puts the camera at infinity and the user sees black.
 */
export function isDegenerateBox(box: Box): boolean {
  if (!isFiniteBox(box)) return true;
  const [w, h, d] = boxSize(box);
  return Math.max(w, h, d) < 1e-4;
}

// ---------------------------------------------------------------------------
// Framing
// ---------------------------------------------------------------------------

/**
 * World height that room elevations are measured from.
 *
 * The lowest point of the model, until there is a basement: then the model
 * starts below its ground floor, by as much as the lowest room is.
 */
export function datumOf(
  box: { readonly min: ArrayLike<number> } | null,
  rooms: readonly { readonly elevation: number }[],
): number {
  const lowest = box && Number.isFinite(box.min[1]) ? box.min[1] : 0;
  return lowest - rooms.reduce((least, room) => Math.min(least, room.elevation), 0);
}

export interface FitResult {
  readonly position: Vec3;
  readonly target: Vec3;
  readonly near: number;
  readonly far: number;
  /** Distance from target to camera — handy for setting orbit limits. */
  readonly distance: number;
}

export interface FitOptions {
  /** Vertical field of view, degrees. */
  readonly fov?: number;
  /** Viewport aspect ratio (width / height). */
  readonly aspect?: number;
  /** Extra room around the model. 1.0 is a tight fit. */
  readonly padding?: number;
  /**
   * Unit vector from the target toward the camera. The default is a raised
   * three-quarter view: architectural drawings are conventionally shown this
   * way because it reads plan and elevation at once, and a dead-on front view
   * flattens the building into a facade.
   */
  readonly direction?: Vec3;
}

const DEFAULT_DIRECTION: Vec3 = normalise([1, 0.95, 1]);

function normalise(v: Vec3): Vec3 {
  const length = Math.hypot(v[0], v[1], v[2]);
  if (length < 1e-9) return [0, 0, 1];
  return [v[0] / length, v[1] / length, v[2] / length];
}

/**
 * Place the camera so the whole box fits the frame.
 *
 * Solved per corner, with perspective: a corner nearer the camera takes up
 * more of the frame than its size alone suggests. Fitting the box's extent as
 * if it all stood at the target's depth ran the near corner of a long building
 * off the bottom of the screen.
 */
export function fitCameraToBox(box: Box, options: FitOptions = {}): FitResult {
  const fov = options.fov ?? 50;
  const aspect = options.aspect ?? 16 / 9;
  const padding = options.padding ?? 1.22;
  const direction = options.direction ? normalise(options.direction) : DEFAULT_DIRECTION;

  const safe: Box = isDegenerateBox(box)
    ? { min: [-1, -1, -1], max: [1, 1, 1] }
    : box;

  const target = boxCenter(safe);

  const vFov = (fov * Math.PI) / 180;
  const hFov = 2 * Math.atan(Math.tan(vFov / 2) * aspect);

  // The camera's right and up axes, looking back along `direction`.
  const [dx, dy, dz] = direction;
  const right = Math.hypot(dx, dz) < 1e-6 ? ([1, 0, 0] as Vec3) : normalise([dz, 0, -dx]);
  const up: Vec3 = [
    dy * right[2] - dz * right[1],
    dz * right[0] - dx * right[2],
    dx * right[1] - dy * right[0],
  ];
  const dot = (a: Vec3, b: Vec3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

  let distance = 0.1;
  for (const x of [safe.min[0], safe.max[0]]) {
    for (const y of [safe.min[1], safe.max[1]]) {
      for (const z of [safe.min[2], safe.max[2]]) {
        const corner: Vec3 = [x - target[0], y - target[1], z - target[2]];
        const nearer = dot(corner, direction);
        distance = Math.max(
          distance,
          nearer + (Math.abs(dot(corner, right)) * padding) / Math.tan(hFov / 2),
          nearer + (Math.abs(dot(corner, up)) * padding) / Math.tan(vFov / 2),
        );
      }
    }
  }

  const position: Vec3 = [
    target[0] + direction[0] * distance,
    target[1] + direction[1] * distance,
    target[2] + direction[2] * distance,
  ];

  const radius = boxRadius(safe);
  return {
    position,
    target,
    // Clamped so a large building does not push `near` out far enough to clip
    // the wall you are standing next to after switching into walk mode.
    near: Math.max(0.01, Math.min(0.1, radius / 1000)),
    far: Math.max(100, (distance + radius) * 4),
    distance,
  };
}

// ---------------------------------------------------------------------------
// Walk mode entry
// ---------------------------------------------------------------------------

export interface SpawnOptions {
  readonly eyeHeight?: number;
  /** Prefer this plan position, e.g. the centre of the largest room. */
  readonly preferred?: readonly [number, number];
}

/**
 * A sensible place to stand when entering walk mode.
 *
 * Defaults to the centre of the plan at eye height, which for a single
 * building is reliably inside it. A caller with room metadata should pass the
 * largest room's centre, which is better still — the plan centre of an L-shaped
 * building can land in the notch, outside the walls.
 */
export function interiorSpawn(box: Box, options: SpawnOptions = {}): Vec3 {
  const eyeHeight = options.eyeHeight ?? 1.65;
  const centre = boxCenter(box);
  const floor = Number.isFinite(box.min[1]) ? box.min[1] : 0;

  if (options.preferred) {
    const [x, , z] = planToViewer(options.preferred[0], options.preferred[1]);
    return [x, floor + eyeHeight, z];
  }
  return [centre[0], floor + eyeHeight, centre[2]];
}

/**
 * Height to start a downward floor probe from, given where the eyes are.
 *
 * The probe must begin just above the **feet**, not above the head. Starting a
 * whole storey up — as this did with `eyeY + 3` — puts the ray's origin above
 * the ceiling of a standard 3 m room, so the first surface it meets on the way
 * down is the roof, and the camera is then placed an eye height above *that*:
 * standing on the roof rather than in the building.
 *
 * The margin only has to clear being slightly sunk into the floor, so it is
 * deliberately far smaller than any storey height.
 */
export const FLOOR_PROBE_MARGIN = 0.3;

export function floorProbeHeight(eyeY: number, eyeHeight: number): number {
  return eyeY - eyeHeight + FLOOR_PROBE_MARGIN;
}

/**
 * Where to stand to view a room, and what to look at.
 *
 * Stands back from the room centre along its shorter axis so the whole room is
 * in frame rather than the camera being buried in the middle of the furniture.
 */
export function roomViewpoint(
  boundsMin: readonly [number, number],
  boundsMax: readonly [number, number],
  eyeHeight: number,
  floorY = 0,
): { position: Vec3; target: Vec3 } {
  const cx = (boundsMin[0] + boundsMax[0]) / 2;
  const cy = (boundsMin[1] + boundsMax[1]) / 2;
  const width = Math.abs(boundsMax[0] - boundsMin[0]);
  const depth = Math.abs(boundsMax[1] - boundsMin[1]);

  const target = planToViewer(cx, cy, floorY + eyeHeight * 0.85);

  // Back off along whichever axis is longer, so the camera ends up at the
  // short end of a long room looking down it.
  const backoff = Math.max(0.9, Math.min(width, depth) * 0.34);
  const position: Vec3 =
    width >= depth
      ? planToViewer(cx - width / 2 + backoff, cy, floorY + eyeHeight)
      : planToViewer(cx, cy - depth / 2 + backoff, floorY + eyeHeight);

  return { position, target };
}

// ---------------------------------------------------------------------------
// Look direction
// ---------------------------------------------------------------------------

/**
 * Yaw and pitch that point from `position` at `target`.
 *
 * Yaw is measured the way `WalkController` applies it: rotation about +Y, with
 * 0 looking down −Z, which is the direction a default three.js camera faces.
 */
export function lookAngles(
  position: Vec3,
  target: Vec3,
): { yaw: number; pitch: number } {
  const dx = target[0] - position[0];
  const dy = target[1] - position[1];
  const dz = target[2] - position[2];

  const horizontal = Math.hypot(dx, dz);
  return {
    yaw: Math.atan2(-dx, -dz),
    pitch: Math.atan2(dy, horizontal || 1e-9),
  };
}
