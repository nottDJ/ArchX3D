/**
 * A small building whose doors and windows move, as a GLB.
 *
 * Written by hand to the generator's contract (see `lib/viewer/openings.ts`)
 * rather than taken from a build, so every number in it is known. Two storeys,
 * each a 10 x 8 m floor with a wall across at x = 5:
 *
 *      8 ┌──────────┬──────────┐     ground floor, doors named
 *        │          │          │       front   double, south wall
 *        │   west   │   east   │       mid     single, +90°, the wall across
 *        │         mid         │       patio   sliding, east wall
 *        │          │        patio     garage  overhead, west wall
 *      0 └──front───┴──────────┘       sash    window, north wall, -70°
 *        0          5         10       bath    0.6 m, in a free wall at 30°
 *
 * Upstairs the wall across has a door that is also called "mid" — ids repeat
 * between storeys — and opens the other way, -90°.
 *
 *     node tests/fixtures/openingsGlb.cjs out.glb            the building
 *     node tests/fixtures/openingsGlb.cjs out.glb --large    240 doors, 260 windows
 *     node tests/fixtures/openingsGlb.cjs out.glb --tower    40 storeys, 39 of them alike
 */

const HEIGHT = 2.8;
const STOREY = 3;
const THICK = 0.2;
const LEAF = 0.04;
const FRAME = 0.05;

class Glb {
  constructor() {
    this.chunks = [];
    this.bytes = 0;
    this.shared = new Map();
    this.json = {
      asset: { version: "2.0", generator: "archx3d test fixture" },
      scene: 0,
      scenes: [{ nodes: [], extras: {} }],
      nodes: [],
      meshes: [],
      materials: [],
      accessors: [],
      bufferViews: [],
      buffers: [],
    };
  }

  material(name, color, alpha = 1) {
    this.json.materials.push({
      name,
      pbrMetallicRoughness: { baseColorFactor: [...color, alpha], metallicFactor: 0, roughnessFactor: 0.7 },
      ...(alpha < 1 ? { alphaMode: "BLEND" } : {}),
      doubleSided: alpha < 1,
    });
    return this.json.materials.length - 1;
  }

  accessor(array, type, componentType, extra = {}) {
    const buffer = Buffer.from(array.buffer, array.byteOffset, array.byteLength);
    this.json.bufferViews.push({ buffer: 0, byteOffset: this.bytes, byteLength: buffer.length });
    this.chunks.push(buffer);
    this.bytes += buffer.length;
    const pad = (4 - (this.bytes % 4)) % 4;
    if (pad) this.chunks.push(Buffer.alloc(pad));
    this.bytes += pad;
    const size = { SCALAR: 1, VEC3: 3 }[type];
    this.json.accessors.push({
      bufferView: this.json.bufferViews.length - 1,
      componentType,
      type,
      count: array.length / size,
      ...extra,
    });
    return this.json.accessors.length - 1;
  }

  /** A mesh of axis-aligned boxes, each `[min, max]`. The same boxes share one mesh. */
  boxes(list, material) {
    const key = JSON.stringify([list, material]);
    if (this.shared.has(key)) return this.shared.get(key);
    const positions = [];
    const normals = [];
    const indices = [];
    for (const [a, b] of list) {
      for (const axis of [0, 1, 2]) {
        for (const side of [0, 1]) {
          const [u, v] = [(axis + 1) % 3, (axis + 2) % 3];
          const first = positions.length / 3;
          for (const [p, q] of [[0, 0], [1, 0], [1, 1], [0, 1]]) {
            const point = [0, 0, 0];
            point[axis] = side ? b[axis] : a[axis];
            point[u] = p ? b[u] : a[u];
            point[v] = q ? b[v] : a[v];
            positions.push(...point);
            normals.push(...[0, 1, 2].map((i) => (i === axis ? (side ? 1 : -1) : 0)));
          }
          const quad = side ? [0, 1, 2, 0, 2, 3] : [0, 2, 1, 0, 3, 2];
          indices.push(...quad.map((i) => first + i));
        }
      }
    }
    const min = [0, 1, 2].map((i) => Math.min(...positions.filter((_, k) => k % 3 === i)));
    const max = [0, 1, 2].map((i) => Math.max(...positions.filter((_, k) => k % 3 === i)));
    this.json.meshes.push({
      primitives: [{
        attributes: {
          POSITION: this.accessor(new Float32Array(positions), "VEC3", 5126, { min, max }),
          NORMAL: this.accessor(new Float32Array(normals), "VEC3", 5126),
        },
        indices: this.accessor(new Uint32Array(indices), "SCALAR", 5125),
        material,
      }],
    });
    this.shared.set(key, this.json.meshes.length - 1);
    return this.json.meshes.length - 1;
  }

  node(node, parent = null) {
    this.json.nodes.push(node);
    const id = this.json.nodes.length - 1;
    if (parent === null) this.json.scenes[0].nodes.push(id);
    else (this.json.nodes[parent].children ??= []).push(id);
    return id;
  }

  toBuffer() {
    this.json.buffers = [{ byteLength: this.bytes }];
    let text = Buffer.from(JSON.stringify(this.json));
    text = Buffer.concat([text, Buffer.alloc((4 - (text.length % 4)) % 4, 0x20)]);
    const bin = Buffer.concat(this.chunks);
    const header = Buffer.alloc(20);
    header.write("glTF", 0);
    header.writeUInt32LE(2, 4);
    header.writeUInt32LE(28 + text.length + bin.length, 8);
    header.writeUInt32LE(text.length, 12);
    header.write("JSON", 16);
    const binHeader = Buffer.alloc(8);
    binHeader.writeUInt32LE(bin.length, 0);
    binHeader.write("BIN\0", 4);
    return Buffer.concat([header, text, binHeader, bin]);
  }
}

/** Rotation about +Y as a glTF quaternion. */
const turn = (radians) => [0, Math.sin(radians / 2), 0, Math.cos(radians / 2)];

/** Plan metres to the file's Y-up frame. */
const at = (x, y, height) => [x, height, -y];

/**
 * A straight wall from `from` to `to` in plan, with holes, frames and leaves.
 *
 * An opening is `{ id, at, width, sill, head, ... }`, `at` being its near edge
 * measured along the wall. Everything is built in the wall's own frame, +X
 * along it, and placed by one rotation — which is how a leaf in an angled wall
 * comes to rest at an angle.
 */
function wall(glb, look, { from, to, level, name, openings = [] }) {
  const base = level * STOREY;
  const length = Math.hypot(to[0] - from[0], to[1] - from[1]);
  const angle = Math.atan2(to[1] - from[1], to[0] - from[0]);
  const place = { translation: at(from[0], from[1], base), rotation: turn(angle) };
  const half = THICK / 2;

  const solid = [];
  let edge = 0;
  for (const o of [...openings].sort((a, b) => a.at - b.at)) {
    const { sill = 0, head = 2.1 } = o;
    solid.push([[edge, 0, -half], [o.at, HEIGHT, half]]);
    if (sill > 0) solid.push([[o.at, 0, -half], [o.at + o.width, sill, half]]);
    solid.push([[o.at, head, -half], [o.at + o.width, HEIGHT, half]]);
    edge = o.at + o.width;
  }
  solid.push([[edge, 0, -half], [length, HEIGHT, half]]);
  glb.node({ name, mesh: glb.boxes(solid, look.wall), ...place, extras: { archx3d_kind: "wall" } });

  for (const o of openings) {
    const { sill = 0, head = 2.1 } = o;
    const bottom = sill > 0 ? FRAME : 0;
    const clear = o.width - 2 * FRAME;
    const tall = head - sill - bottom - FRAME;
    const frame = [
      [[o.at, sill, -half], [o.at + FRAME, head, half]],
      [[o.at + o.width - FRAME, sill, -half], [o.at + o.width, head, half]],
      [[o.at, head - FRAME, -half], [o.at + o.width, head, half]],
    ];
    if (sill > 0) frame.push([[o.at, sill, -half], [o.at + o.width, sill + FRAME, half]]);
    glb.node({ name: `Frame.${o.id}`, mesh: glb.boxes(frame, look.frame), ...place, extras: { archx3d_kind: "opening" } });

    const count = o.double ? 2 : 1;
    for (let n = 0; n < count; n += 1) {
      // The second leaf of a pair hangs on the far jamb, so its +X runs back.
      const flipped = n === 1;
      const along = flipped ? o.at + o.width - FRAME : o.at + FRAME;
      const [c, s] = [Math.cos(angle), Math.sin(angle)];
      const wide = clear / count;
      const node = glb.node({
        name: `${o.window ? "Window" : "Door"}.${o.id}.${n}`,
        translation: at(from[0] + c * along, from[1] + s * along, base + sill + bottom),
        rotation: turn(angle + (flipped ? Math.PI : 0)),
        extras: {
          archx3d_kind: "opening",
          archx3d_building: 0,
          archx3d_level: level,
          archx3d_elevation: base,
          archx3d_part: o.window ? "window_sash" : "door_leaf",
          archx3d_opening: o.id,
          archx3d_motion: o.motion ?? "swing",
          archx3d_motion_source: o.assumed ? "assumed" : "drawn",
          ...(o.angle ? { archx3d_open_angle: flipped ? -o.angle : o.angle } : {}),
          ...(o.slide ? { archx3d_slide_m: o.slide } : {}),
          // Up and over: lifted by its own height, laid flat under the head.
          ...(o.tilt ? { archx3d_lift_m: tall, archx3d_tilt_deg: o.tilt } : {}),
        },
      });
      const thin = LEAF / 2;
      if (o.window) {
        const r = 0.05;
        glb.node({ name: "sash", mesh: glb.boxes([
          [[0, 0, -thin], [r, tall, thin]], [[wide - r, 0, -thin], [wide, tall, thin]],
          [[r, 0, -thin], [wide - r, r, thin]], [[r, tall - r, -thin], [wide - r, tall, thin]],
        ], look.frame) }, node);
        glb.node({ name: "glass", mesh: glb.boxes([[[r, r, -0.005], [wide - r, tall - r, 0.005]]], look.glass) }, node);
      } else {
        glb.node({ name: "panel", mesh: glb.boxes([[[0, 0, -thin], [wide, tall, thin]]], look.door) }, node);
        glb.node({ name: "handle", mesh: glb.boxes([
          [[wide - 0.15, 1, thin], [wide - 0.05, 1.03, thin + 0.06]],
          [[wide - 0.15, 1, -thin - 0.06], [wide - 0.05, 1.03, -thin]],
        ], look.metal) }, node);
      }
    }
  }
}

function looks(glb) {
  return {
    wall: glb.material("Wall", [0.86, 0.84, 0.8]),
    floor: glb.material("Floor", [0.55, 0.45, 0.36]),
    roof: glb.material("Ceiling", [0.9, 0.9, 0.9]),
    frame: glb.material("Frame", [0.95, 0.95, 0.95]),
    door: glb.material("DoorLeaf", [0.45, 0.27, 0.16]),
    metal: glb.material("Metal", [0.3, 0.3, 0.32]),
    glass: glb.material("Glass", [0.6, 0.8, 0.9], 0.3),
  };
}

function slab(glb, look, level, x, y, top, kind = "floor") {
  glb.node({
    name: kind === "roof" ? "Ceiling" : `Floor_${level}`,
    mesh: glb.boxes([[[0, top - 0.12, -y], [x, top, 0]]], kind === "roof" ? look.roof : look.floor),
    extras: { archx3d_kind: kind },
  });
}

function room(id, name, level, x0, y0, x1, y1) {
  return {
    id, name, room_type: "room", area_m2: (x1 - x0) * (y1 - y0), ceiling_height: HEIGHT,
    elevation: level * STOREY, bounds_min: [x0, y0], bounds_max: [x1, y1],
    polygon: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], connected_to: [], object_count: 0,
  };
}

function finish(glb, rooms) {
  glb.json.scenes[0].extras.archx3d = JSON.stringify({
    version: "1.1", generator: "archx3d", up_axis: "Y", units: "metre", rooms,
  });
  return glb.toBuffer();
}

function building() {
  const glb = new Glb();
  const look = looks(glb);
  for (const level of [0, 1]) {
    slab(glb, look, level, 10, 8, level * STOREY);
    const ground = level === 0;
    wall(glb, look, { name: `South_${level}`, level, from: [0, 0], to: [10, 0], openings: ground
      ? [{ id: "front", at: 1.5, width: 1.5, double: true, angle: 90 }] : [] });
    wall(glb, look, { name: `East_${level}`, level, from: [10, 0], to: [10, 8], openings: ground
      ? [{ id: "patio", at: 1, width: 1.2, motion: "slide", slide: 1.1 }] : [] });
    wall(glb, look, { name: `North_${level}`, level, from: [10, 8], to: [0, 8], openings: ground
      ? [{ id: "sash", at: 7, width: 1, sill: 0.9, window: true, angle: -70, assumed: true }] : [] });
    wall(glb, look, { name: `West_${level}`, level, from: [0, 8], to: [0, 0], openings: ground
      ? [{ id: "garage", at: 1, width: 2.4, motion: "overhead", tilt: -90 }] : [] });
    wall(glb, look, { name: `Across_${level}`, level, from: [5, 0], to: [5, 8],
      openings: [{ id: "mid", at: 3.5, width: 0.9, angle: ground ? 90 : -90 }] });
  }
  const c = Math.cos(Math.PI / 6);
  const s = Math.sin(Math.PI / 6);
  wall(glb, look, { name: "Angled", level: 0, from: [6, 5], to: [6 + 3 * c, 5 + 3 * s],
    openings: [{ id: "bath", at: 1, width: 0.6, angle: 90 }] });
  slab(glb, look, 2, 10, 8, 2 * STOREY, "roof");
  return finish(glb, [
    room("w0", "Living Room", 0, 0, 0, 5, 8), room("e0", "Kitchen", 0, 5, 0, 10, 8),
    room("w1", "Bedroom", 1, 0, 0, 5, 8), room("e1", "Study", 1, 5, 0, 10, 8),
  ]);
}

/** Five storeys, 48 doors and 52 windows on each: the largest plan's leaves. */
function large() {
  const glb = new Glb();
  const look = looks(glb);
  const rooms = [];
  const bays = 13;
  const bay = 4;
  for (let level = 0; level < 5; level += 1) {
    slab(glb, look, level, bays * bay, 20, level * STOREY);
    const x1 = bays * bay;
    for (const [row, y] of [[0, 0], [1, 6.67], [2, 13.33], [3, 20]]) {
      const outer = row === 0 || row === 3;
      const openings = Array.from({ length: bays }, (_, i) => outer
        ? [{ id: `w${row}_${i}a`, at: i * bay + 0.5, width: 1.2, sill: 0.9, window: true, angle: 80 },
          { id: `w${row}_${i}b`, at: i * bay + 2.3, width: 1.2, sill: 0.9, window: true, angle: -80 }]
        : [{ id: `d${row}_${i}`, at: i * bay + 1.5, width: 0.9, angle: i % 2 ? 90 : -90 }]).flat();
      wall(glb, look, { name: `Long_${level}_${row}`, level, from: [0, y], to: [x1, y], openings });
    }
    for (let i = 0; i <= bays; i += 1) {
      const openings = i >= 1 && i <= 11
        ? [{ id: `c${i}a`, at: 2.5, width: 0.9, angle: 90 }, { id: `c${i}b`, at: 16, width: 0.9, angle: -90 }] : [];
      wall(glb, look, { name: `Cross_${level}_${i}`, level, from: [i * bay, 0], to: [i * bay, 20], openings });
    }
    for (let i = 0; i < bays; i += 1) {
      rooms.push(room(`r${level}_${i}`, `Room ${level}.${i}`, level, i * bay, 0, (i + 1) * bay, 6.67));
    }
  }
  slab(glb, look, 5, bays * bay, 20, 5 * STOREY, "roof");
  return finish(glb, rooms);
}

/**
 * A tower whose upper floors repeat one plan, the way a build writes it.
 *
 * Every mesh of a repeated storey is written once and placed by one node per
 * storey, raised by the node alone. Storey 0 is a hall without the wall across,
 * storeys 1 to `storeys - 1` are alike: two rooms, a wall across at x = 5 with a
 * door at y 3.5 to 4.4, a table and a lamp-less ceiling. Over them all, a roof.
 * With `odd`, that storey has a wall of its own as well.
 */
function tower(storeys = 10, { odd = null } = {}) {
  const glb = new Glb();
  const look = looks(glb);
  const rooms = [];
  const half = THICK / 2;
  for (let level = 0; level < storeys; level += 1) {
    const up = level * STOREY;
    const extras = (kind) => ({
      archx3d_kind: kind, archx3d_building: "b1", archx3d_level: `b1.l${level}`, archx3d_elevation: up,
    });
    const put = (name, kind, boxes, material) => glb.node({
      name: `${name}.b1.l${level}`, mesh: glb.boxes(boxes, material), translation: [0, up, 0], extras: extras(kind),
    });
    put("Floor", "floor", [[[0, -0.12, -8], [10, 0, 0]]], look.floor);
    put("Ceiling", "roof", [[[0, HEIGHT, -8], [10, HEIGHT + 0.05, 0]]], look.roof);
    const walls = [
      [[0, 0, -half], [10, HEIGHT, half]], [[0, 0, -8 - half], [10, HEIGHT, -8 + half]],
      [[-half, 0, -8], [half, HEIGHT, 0]], [[10 - half, 0, -8], [10 + half, HEIGHT, 0]],
    ];
    const hall = level === 0;
    if (!hall) {
      walls.push([[5 - half, 0, -3.5], [5 + half, HEIGHT, 0]], [[5 - half, 0, -8], [5 + half, HEIGHT, -4.4]],
        [[5 - half, 2.1, -4.4], [5 + half, HEIGHT, -3.5]]);
    }
    if (level === odd) walls.push([[7, 0, -8], [7.2, HEIGHT, -5]]);
    put("Walls", "wall", walls, look.wall);
    if (!hall) {
      const door = glb.node({
        name: `Door.mid.${level}`, translation: [5, up, -3.5], rotation: turn(Math.PI / 2),
        extras: {
          ...extras("opening"), archx3d_part: "door_leaf", archx3d_opening: `mid.${level}`,
          archx3d_motion: "swing", archx3d_motion_source: "drawn", archx3d_open_angle: 90,
        },
      });
      glb.node({ name: "panel", mesh: glb.boxes([[[0, 0, -LEAF / 2], [0.9, 2.1, LEAF / 2]]], look.door) }, door);
    }
    // Furniture says its room and nothing about a storey.
    glb.node({
      name: `table_${level}`, mesh: glb.boxes([[[1, 0, -2], [2, 0.75, -1]]], look.metal), translation: [0, up, 0],
      extras: { archx3d_kind: "furniture", archx3d_room: `a${level}` },
    });
    rooms.push(...(hall
      ? [room("a0", "Hall", 0, 0, 0, 10, 8)]
      : [room(`a${level}`, "Living Room", level, 0, 0, 5, 8), room(`b${level}`, "Bedroom", level, 5, 0, 10, 8)]));
  }
  glb.node({
    name: "Roof", mesh: glb.boxes([[[-1, 0, -9], [11, 0.2, 1]]], look.roof), translation: [0, storeys * STOREY, 0],
    extras: { archx3d_kind: "roof" },
  });
  return finish(glb, rooms);
}

module.exports = { building, large, tower };

if (require.main === module) {
  const [out, flag] = process.argv.slice(2);
  const made = { "--large": large, "--tower": () => tower(40) }[flag] ?? building;
  require("node:fs").writeFileSync(out, made());
}
