/**
 * ArchX3D — Scene manifest parsing
 * ================================
 * Reads the `archx3d` block the generator writes onto the glTF scene, and
 * survives every version of the file that does not have one.
 *
 * The generator stamps `bpy.context.scene["archx3d"]` with a JSON string, which
 * `export_extras=True` carries into the glTF scene's `extras`. `GLTFLoader`
 * copies scene extras onto `gltf.scene.userData`.
 *
 * Everything here is defensive. The manifest is optional by design: a GLB built
 * before the metadata pass, or by a third-party tool, must still open — it just
 * loses room navigation and the minimap, which is exactly what "gracefully
 * disable" means. So a missing block, a malformed one, a truncated room list
 * and a room with no polygon all produce the same outcome: as much as can be
 * read, and no exception.
 */

import type { ManifestLighting, RoomInfo, SceneManifest } from "../../types/viewer";
import { pointInPolygon } from "./polygon";

const EMPTY: SceneManifest = {
  version: "0",
  generator: "unknown",
  up_axis: "Y",
  units: "metre",
  rooms: [],
  lighting: null,
};

// ---------------------------------------------------------------------------
// Coercion helpers
// ---------------------------------------------------------------------------

function num(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function str(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

function pair(value: unknown): readonly [number, number] | null {
  if (!Array.isArray(value) || value.length < 2) return null;
  const x = value[0];
  const y = value[1];
  if (typeof x !== "number" || typeof y !== "number") return null;
  if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
  return [x, y];
}

function polygon(value: unknown): ReadonlyArray<readonly [number, number]> {
  if (!Array.isArray(value)) return [];
  const points: Array<readonly [number, number]> = [];
  for (const entry of value) {
    const point = pair(entry);
    if (point) points.push(point);
  }
  return points;
}

/** Turn `living_room` into `Living Room` for a room with no name. */
function titleCase(value: string): string {
  return value
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .trim();
}

// ---------------------------------------------------------------------------
// Rooms
// ---------------------------------------------------------------------------

/**
 * Parse one room, or `null` if it has no usable footprint.
 *
 * A room without bounds cannot be flown to, drawn on a minimap, or highlighted,
 * so admitting it would put a dead entry in the room list. Dropping it is the
 * honest outcome — the same reasoning the pipeline applies to a detection it
 * cannot place.
 */
export function parseRoom(raw: unknown): RoomInfo | null {
  if (typeof raw !== "object" || raw === null) return null;
  const input = raw as Record<string, unknown>;

  const id = str(input.id);
  if (!id) return null;

  const boundsMin = pair(input.bounds_min);
  const boundsMax = pair(input.bounds_max);
  if (!boundsMin || !boundsMax) return null;

  // A zero-area room is a segmentation artefact, not a place you can stand.
  if (
    Math.abs(boundsMax[0] - boundsMin[0]) < 1e-3 ||
    Math.abs(boundsMax[1] - boundsMin[1]) < 1e-3
  ) {
    return null;
  }

  const roomType = str(input.room_type, "room");

  return {
    id,
    name: roomName(str(input.name), roomType) || id,
    room_type: roomType,
    style: str(input.style) || undefined,
    area_m2: num(input.area_m2),
    // A room with no stated height still needs one to stand in.
    ceiling_height: num(input.ceiling_height, 3),
    // Manifest 1.0 had no elevation; every room in such a file is read as
    // ground level, which is what a single-storey model means anyway.
    elevation: num(input.elevation),
    bounds_min: boundsMin,
    bounds_max: boundsMax,
    polygon: polygon(input.polygon),
    connected_to: Array.isArray(input.connected_to)
      ? input.connected_to.filter((v): v is string => typeof v === "string")
      : [],
    object_count: Math.max(0, Math.round(num(input.object_count))),
  };
}

// ---------------------------------------------------------------------------
// Lighting
// ---------------------------------------------------------------------------

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function finite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/**
 * The build's lighting (manifest 1.2+), or `null`.
 *
 * All or nothing: "As built" reproduces this exactly, so a block missing a
 * number is treated as absent — the viewer then falls back to the file's own
 * lights — rather than half-applied with defaults nobody chose.
 */
export function parseLighting(raw: unknown): ManifestLighting | null {
  const input = record(raw);
  if (!input) return null;
  const sun = record(input.sun);
  const sky = record(input.sky);
  const interior = record(input.interior);
  const viewer = record(input.viewer);
  if (!sun || !sky || !interior || !viewer) return null;

  const numbers = [
    sun.azimuth_deg, sun.elevation_deg, sun.strength, sun.temperature_k, sun.softness,
    sky.strength, sky.temperature_k, interior.power_scale, interior.temperature_k,
    viewer.exposure, viewer.ambient,
  ];
  if (!numbers.every(finite)) return null;
  if (typeof sun.enabled !== "boolean" || typeof interior.enabled !== "boolean") return null;

  return {
    preset: str(input.preset, "custom"),
    based_on: typeof input.based_on === "string" ? input.based_on : undefined,
    sun: {
      enabled: sun.enabled,
      azimuth_deg: sun.azimuth_deg as number,
      elevation_deg: sun.elevation_deg as number,
      strength: sun.strength as number,
      temperature_k: sun.temperature_k as number,
      softness: sun.softness as number,
    },
    sky: { strength: sky.strength as number, temperature_k: sky.temperature_k as number },
    interior: {
      enabled: interior.enabled,
      power_scale: interior.power_scale as number,
      temperature_k: interior.temperature_k as number,
    },
    viewer: {
      environment: str(viewer.environment, "studio"),
      exposure: viewer.exposure as number,
      tone_mapping: str(viewer.tone_mapping, "aces"),
      ambient: viewer.ambient as number,
    },
  };
}

// ---------------------------------------------------------------------------
// Manifest
// ---------------------------------------------------------------------------

/**
 * Parse the manifest from a scene's `userData`.
 *
 * Accepts the value as either a JSON string (how Blender custom properties
 * travel) or an already-parsed object (how a hand-authored glTF might carry
 * it), because both are legitimate and the difference is not the caller's
 * problem.
 */
export function parseManifest(userData: unknown): SceneManifest {
  if (typeof userData !== "object" || userData === null) return EMPTY;

  const block = (userData as Record<string, unknown>).archx3d;
  if (block === undefined || block === null) return EMPTY;

  let payload: unknown = block;
  if (typeof block === "string") {
    try {
      payload = JSON.parse(block);
    } catch {
      return EMPTY;
    }
  }

  if (typeof payload !== "object" || payload === null) return EMPTY;
  const input = payload as Record<string, unknown>;

  const rooms: RoomInfo[] = [];
  if (Array.isArray(input.rooms)) {
    for (const entry of input.rooms) {
      const room = parseRoom(entry);
      if (room) rooms.push(room);
    }
  }

  return {
    version: str(input.version, "0"),
    generator: str(input.generator, "unknown"),
    // Anything other than an explicit Z means Y, which is what glTF mandates
    // and what every exporter produces.
    up_axis: input.up_axis === "Z" ? "Z" : "Y",
    units: str(input.units, "metre"),
    // Largest first, so the room list opens on the space that matters most and
    // `interiorSpawn` has an obvious room to prefer.
    rooms: rooms.sort((a, b) => b.area_m2 - a.area_m2),
    lighting: parseLighting(input.lighting),
  };
}

/** True when there is enough metadata for room navigation and the minimap. */
export function hasRoomMetadata(manifest: SceneManifest): boolean {
  return manifest.rooms.length > 0;
}

/** Plan-space bounding box of every room, for the minimap's viewBox. */
export function roomsExtent(
  rooms: readonly RoomInfo[],
): { min: readonly [number, number]; max: readonly [number, number] } | null {
  if (rooms.length === 0) return null;

  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;

  for (const room of rooms) {
    minX = Math.min(minX, room.bounds_min[0]);
    minY = Math.min(minY, room.bounds_min[1]);
    maxX = Math.max(maxX, room.bounds_max[0]);
    maxY = Math.max(maxY, room.bounds_max[1]);
  }

  if (!Number.isFinite(minX) || !Number.isFinite(minY)) return null;
  return { min: [minX, minY], max: [maxX, maxY] };
}

/**
 * Which room contains a plan point, or `null` outside every room.
 *
 * The outline decides where there is one: the box of an L-shaped living room
 * covers the bedroom in its corner. `height` is above the model's datum and
 * picks the storey; without it a two-storey house, whose rooms lie over each
 * other in plan, named whichever room was larger.
 */
export function roomAt(
  rooms: readonly RoomInfo[],
  x: number,
  y: number,
  height?: number,
): RoomInfo | null {
  for (const room of rooms) {
    if (
      height !== undefined &&
      (height < room.elevation || height > room.elevation + room.ceiling_height + STOREY_SLACK)
    ) {
      continue;
    }
    if (
      x >= room.bounds_min[0] &&
      x <= room.bounds_max[0] &&
      y >= room.bounds_min[1] &&
      y <= room.bounds_max[1] &&
      (room.polygon.length < 3 || pointInPolygon([x, y], room.polygon))
    ) {
      return room;
    }
  }
  return null;
}

/** The thickness of a floor slab, which belongs to neither storey. */
const STOREY_SLACK = 0.2;

/** Rooms whose floors are closer than this are on one storey, split levels included. */
const STOREY_GAP = 1.5;

export interface Storey {
  readonly label: string;
  readonly rooms: readonly RoomInfo[];
}

/** Rooms by storey, lowest first. One entry for a single-storey building. */
export function storeysOf(rooms: readonly RoomInfo[]): Storey[] {
  const groups: { base: number; rooms: RoomInfo[] }[] = [];
  for (const room of [...rooms].sort((a, b) => a.elevation - b.elevation)) {
    const last = groups[groups.length - 1];
    if (last && room.elevation - last.base < STOREY_GAP) last.rooms.push(room);
    else groups.push({ base: room.elevation, rooms: [room] });
  }
  return groups.map((group, i) => ({
    label: `Level ${i + 1}`,
    rooms: group.rooms.sort((a, b) => b.area_m2 - a.area_m2),
  }));
}

/** A room the drawing does not name is a "Room", not an "Unknown". */
function roomName(name: string, roomType: string): string {
  const known = name && name.toLowerCase() !== "unknown" ? name : titleCase(roomType);
  return known.toLowerCase() === "unknown" ? "Room" : known;
}
