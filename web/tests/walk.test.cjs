/**
 * Walk mode: where the camera stands, and that it stays standing (G5).
 *
 * The bug: on a real two-storey drawing the default walk view was black. The
 * renderer was healthy; the camera was 107 m below the ground and falling. The
 * largest room was upstairs, the spawn put the camera at ground height beneath
 * it, the ground slab had a void there, and gravity ran forever.
 *
 * These tests rebuild that configuration in miniature and drive the *real*
 * BVH collider, the real movement integrator and the real spawn logic against
 * it — no GPU, no mocks of the thing that failed.
 *
 *     plan (metres, y up the page)        storeys
 *
 *     12 ┌────┬───────────┐               ground slab: the L of "hall" and
 *        │    │ UPSTAIRS  │               "living" only — nothing under the
 *        │hall│ 48 m², on │               upstairs room, which is also the
 *        │    │ the first │               largest room in the building
 *      4 │    │ floor     │
 *        ├────┴───────────┤               first-floor slab: the whole plan
 *        │     living     │               at 3 m
 *      0 └────────────────┘
 *        0    4           10
 */

const assert = require("node:assert/strict");
const { describe, it } = require("node:test");
const THREE = require("three");

const { buildCollider } = require("../.test-build/viewer/lib/viewer/collider.js");
const { integrateVertical } = require("../.test-build/viewer/lib/viewer/movement.js");
const { interiorSpawn } = require("../.test-build/viewer/lib/viewer/bounds.js");
const { cameraStorageKey } = require("../.test-build/viewer/lib/viewer/settings.js");
const { CANDELA_PER_VIEWER_UNIT, toViewerLightUnits } = require("../.test-build/viewer/lib/viewer/lights.js");
const {
  FALL_OUT_DEPTH,
  SIGHT_SAMPLES,
  chooseWalkSpawn,
  hasFallenOut,
  interiorPoint,
  openestYaw,
  pointInPolygon,
  spawnCandidates,
  supportAt,
} = require("../.test-build/viewer/lib/viewer/spawn.js");

const EYE = 1.65;
const SLAB = 0.12;

/** A horizontal slab whose top face is at `top`, over plan rectangle [x0,x1]x[y0,y1]. */
function slab(x0, x1, y0, y1, top) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(x1 - x0, SLAB, y1 - y0));
  // Plan y maps to viewer -z; see planToViewer.
  mesh.position.set((x0 + x1) / 2, top - SLAB / 2, -(y0 + y1) / 2);
  mesh.updateMatrixWorld(true);
  return mesh;
}

function wall(x0, x1, y0, y1, height) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(x1 - x0, height, y1 - y0));
  mesh.position.set((x0 + x1) / 2, height / 2, -(y0 + y1) / 2);
  mesh.updateMatrixWorld(true);
  return mesh;
}

function rect(id, x0, x1, y0, y1, elevation) {
  return {
    id,
    name: id,
    room_type: "room",
    area_m2: (x1 - x0) * (y1 - y0),
    ceiling_height: 3,
    elevation,
    bounds_min: [x0, y0],
    bounds_max: [x1, y1],
    polygon: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
    connected_to: [],
    object_count: 0,
  };
}

/** The G5 building. Bounds as the viewer measures them: bottom of the ground slab. */
function g5Building() {
  const meshes = [
    slab(0, 10, 0, 4, 0), //   living — ground
    slab(0, 4, 4, 12, 0), //   hall   — ground (nothing at 4-10 x 4-12)
    slab(0, 10, 0, 12, 3), //  first floor, whole plan
    slab(0, 10, 0, 12, 6), //  roof
  ];
  const collider = buildCollider(meshes);
  const box = { min: [0, -SLAB, -12], max: [10, 6, 0] };
  const rooms = [
    // Largest room in the building, and the one the old spawn chose: upstairs.
    rect("upstairs", 4, 10, 4, 12, 3), // 48 m²
    rect("living", 0, 10, 0, 4, 0), //   40 m²
    rect("hall", 0, 4, 4, 12, 0), //     32 m²
  ];
  // The manifest arrives sorted largest-first; make sure that is the case here
  // too so the test does not pass by accident of ordering.
  rooms.sort((a, b) => b.area_m2 - a.area_m2);
  return { collider, box, rooms };
}

/** Run the walk controller's vertical loop: gravity plus capsule resolution. */
function stand(collider, start, seconds = 5, dt = 1 / 60) {
  const eye = new THREE.Vector3(...start);
  const velocity = new THREE.Vector3();
  let grounded = false;
  let lowest = eye.y;
  for (let t = 0; t < seconds; t += dt) {
    velocity.y = integrateVertical(velocity.y, dt, {
      grounded,
      jumpRequested: false,
      jumpEnabled: false,
      gravityEnabled: true,
    });
    grounded = collider.resolve(eye, velocity, dt, { height: EYE, gravity: true }).grounded;
    lowest = Math.min(lowest, eye.y);
    if (!Number.isFinite(eye.y) || eye.y < -500) break;
  }
  return { y: eye.y, lowest };
}

// ---------------------------------------------------------------------------

describe("G5 — the black walk view, reproduced", () => {
  it("the old spawn stood over a void, and gravity dropped it out of the model", () => {
    // Characterises the root cause with the real collider, so a future change
    // that brings the old choice back fails here with the reason attached.
    const { collider, box, rooms } = g5Building();
    const largest = rooms[0];
    assert.equal(largest.id, "upstairs");
    const old = interiorSpawn(box, {
      eyeHeight: EYE,
      preferred: [
        (largest.bounds_min[0] + largest.bounds_max[0]) / 2,
        (largest.bounds_min[1] + largest.bounds_max[1]) / 2,
      ],
    });

    assert.equal(supportAt(collider, old, EYE), null, "no floor under the old spawn");
    const { y } = stand(collider, old, 3);
    assert.ok(hasFallenOut(y, box), `camera should have fallen out, ended at y=${y}`);
  });

  it("chooses a spawn on the storey you walk in on, with a floor under it", () => {
    const { collider, box, rooms } = g5Building();
    const spawn = chooseWalkSpawn(spawnCandidates(rooms, box, EYE), collider, EYE);

    assert.equal(spawn.supported, true);
    assert.equal(spawn.roomId, "living", "largest room on the lowest storey");
    assert.ok(Math.abs(spawn.position[1] - (0 + EYE)) < 1e-6, `eye at ${spawn.position[1]}`);
  });

  it("stays standing: five seconds of gravity from the chosen spawn does not fall", () => {
    const { collider, box, rooms } = g5Building();
    const spawn = chooseWalkSpawn(spawnCandidates(rooms, box, EYE), collider, EYE);
    const { y, lowest } = stand(collider, spawn.position, 5);

    assert.ok(Math.abs(y - EYE) < 0.05, `settled at y=${y}, expected ~${EYE}`);
    assert.ok(lowest > EYE - 0.1, `dipped to y=${lowest}`);
  });

  it("puts an upper-storey room at its own elevation when that is all there is", () => {
    const { collider, box } = g5Building();
    const onlyUpstairs = [rect("upstairs", 4, 10, 4, 12, 3)];
    const spawn = chooseWalkSpawn(spawnCandidates(onlyUpstairs, box, EYE), collider, EYE);

    assert.equal(spawn.supported, true);
    assert.equal(spawn.roomId, "upstairs");
    assert.ok(Math.abs(spawn.position[1] - (3 + EYE)) < 1e-6, `eye at ${spawn.position[1]}`);
    const { y } = stand(collider, spawn.position, 3);
    assert.ok(Math.abs(y - (3 + EYE)) < 0.05, `upstairs settled at y=${y}`);
  });

  it("skips a room with no floor under it and takes the next, for a manifest with no elevations", () => {
    // A 1.0 manifest reads every room as ground level. The upstairs room then
    // looks like a ground-floor room over a void; it must be passed over.
    const { collider, box } = g5Building();
    const flat = [
      rect("upstairs", 4, 10, 4, 12, 0),
      rect("hall", 0, 4, 4, 12, 0),
    ];
    const spawn = chooseWalkSpawn(spawnCandidates(flat, box, EYE), collider, EYE);

    assert.equal(spawn.supported, true);
    assert.equal(spawn.roomId, "hall");
  });

  it("says so when nothing has a floor, so the caller flies instead of falling", () => {
    const collider = buildCollider([wall(0, 0.2, 0, 10, 3), wall(9.8, 10, 0, 10, 3)]);
    const box = { min: [0, 0, -10], max: [10, 3, 0] };
    const spawn = chooseWalkSpawn(
      spawnCandidates([rect("r", 1, 9, 1, 9, 0)], box, EYE),
      collider,
      EYE,
    );
    assert.equal(spawn.supported, false);
  });

  it("returns the best candidate unconfirmed while the collider is still being built", () => {
    const { box, rooms } = g5Building();
    const spawn = chooseWalkSpawn(spawnCandidates(rooms, box, EYE), null, EYE);
    assert.equal(spawn.supported, false);
    assert.equal(spawn.roomId, "living");
  });
});

describe("walk support and recovery", () => {
  it("finds the floor under someone standing, and nothing over a void", () => {
    const { collider } = g5Building();
    assert.ok(Math.abs(supportAt(collider, [2, EYE, -6], EYE)) < 1e-6);
    assert.equal(supportAt(collider, [7, EYE, -9], EYE), null);
    assert.equal(supportAt(collider, [Number.NaN, EYE, 0], EYE), null);
  });

  it("honours the maximum drop when looking for the floor", () => {
    // groundBelow used to ignore maxDrop, so any surface arbitrarily far below
    // counted as "the floor" and a spawn over a void could look supported.
    const { collider } = g5Building();
    assert.equal(collider.groundBelow(2, -6, 5, 1), null, "slab top at 0 is 5 m down");
    assert.ok(Math.abs(collider.groundBelow(2, -6, 1, 5)) < 1e-6);
  });

  it("calls a camera that has dropped a storey below the model fallen out", () => {
    const box = { min: [0, -0.12, 0], max: [10, 6, 10] };
    assert.equal(hasFallenOut(-0.12 - FALL_OUT_DEPTH + 0.01, box), false);
    assert.equal(hasFallenOut(-0.12 - FALL_OUT_DEPTH - 0.01, box), true);
    assert.equal(hasFallenOut(Number.NaN, box), true, "NaN is never somewhere to render from");
    assert.equal(hasFallenOut(-1000, null), false, "no bounds, no judgement");
  });
});

describe("spawn geometry", () => {
  it("stands inside an L-shaped room, not at its bounding-box centre", () => {
    const room = {
      polygon: [[0, 0], [10, 0], [10, 2], [2, 2], [2, 10], [0, 10]],
      bounds_min: [0, 0],
      bounds_max: [10, 10],
    };
    assert.equal(pointInPolygon([5, 5], room.polygon), false, "box centre is outside");
    const p = interiorPoint(room);
    assert.equal(pointInPolygon(p, room.polygon), true, `interior point ${p}`);
  });

  it("orders candidates lowest storey first, largest room first within it", () => {
    const { box, rooms } = g5Building();
    const ids = spawnCandidates(rooms, box, EYE).map((c) => c.roomId);
    assert.deepEqual(ids, ["living", "hall", "upstairs", null]);
  });
});

/** A solid between two heights over a plan rectangle — a lintel, a sill wall. */
function block(x0, x1, y0, y1, bottom, top) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(x1 - x0, top - bottom, y1 - y0));
  mesh.position.set((x0 + x1) / 2, (bottom + top) / 2, -(y0 + y1) / 2);
  mesh.updateMatrixWorld(true);
  return mesh;
}

/** Plan direction a yaw looks along, in the convention of `lookAngles`. */
function planHeading(yaw) {
  // Viewer forward is (-sin, -cos) in (x, z); plan y is viewer -z.
  return [-Math.sin(yaw), Math.cos(yaw)];
}

function turnBetween(a, b) {
  const d = Math.abs(a - b) % (Math.PI * 2);
  return d > Math.PI ? Math.PI * 2 - d : d;
}

describe("which way a fresh walk spawn faces", () => {
  it("looks down the length of a room rather than at the wall toward the building's centre", () => {
    // A 12 x 3 m room along the south edge of a 20 x 20 m building. From its
    // west end the building's centre lies up and to the right — through the
    // room's north wall, 2 m away. The room's own view runs 11 m east.
    const W = 0.2;
    const collider = buildCollider([
      wall(0, 12, 0 - W, 0, 3), //    south
      wall(0, 12, 3, 3 + W, 3), //    north
      wall(0 - W, 0, 0, 3, 3), //     west
      wall(12, 12 + W, 0, 3, 3), //   east
    ]);
    const box = { min: [0, 0, -20], max: [20, 3, 0] };
    const eye = [1, EYE, -1.5];
    const towardCentre = Math.atan2(-(10 - 1), -(-10 - -1.5));

    const yaw = openestYaw(collider, eye, towardCentre, box);
    const [hx, hy] = planHeading(yaw);
    assert.ok(hx > 0.9, `should look east along the room, heading (${hx.toFixed(2)}, ${hy.toFixed(2)})`);

    const blind = collider.clearance(eye[0], eye[1], eye[2], -Math.sin(towardCentre), -Math.cos(towardCentre), 20);
    assert.ok(blind < 2.5, `the old facing met the north wall ${blind.toFixed(2)} m away`);
  });

  it("faces into the building, not out of a wide window, when it knows the building's extent", () => {
    // 12 x 6 m room; the south wall is an 8 m window at eye height. Standing
    // 1 m in from it, a sightline south runs on outdoors forever.
    const W = 0.2;
    const meshes = [
      wall(0, 12, 6, 6 + W, 3), //                north
      wall(0 - W, 0, 0, 6, 3), //                 west
      wall(12, 12 + W, 0, 6, 3), //               east
      wall(0, 2, 0 - W, 0, 3), //                 south, west pier
      wall(10, 12, 0 - W, 0, 3), //               south, east pier
      block(2, 10, 0 - W, 0, 0, 0.9), //          sill wall
      block(2, 10, 0 - W, 0, 2.2, 3), //          lintel
    ];
    const collider = buildCollider(meshes);
    const eye = [6, EYE, -1];

    // "Out" and "in" are the half-planes either side of the window wall; which
    // diagonal wins inside each is a detail of the room's proportions.
    const outdoors = openestYaw(collider, eye, 0, null);
    const out = planHeading(outdoors);
    assert.ok(out[1] < -0.5, `without the extent, the window's endless view wins: (${out})`);

    const box = { min: [0 - W, 0, -(6 + W)], max: [12 + W, 3, 0 + W] };
    const indoors = openestYaw(collider, eye, 0, box);
    const inside = planHeading(indoors);
    assert.ok(inside[1] > 0.5, `with it, the room ahead wins: (${inside})`);
  });

  it("keeps facing the building's centre where every direction is equally open", () => {
    const collider = buildCollider([block(-50, -49, -50, -49, 0, 0.1)]);
    const preferred = 0.3;
    const yaw = openestYaw(collider, [0, EYE, 0], preferred, null);
    assert.ok(turnBetween(yaw, preferred) <= Math.PI / SIGHT_SAMPLES + 1e-9, `turned to ${yaw}`);
  });

  it("does not turn a camera it cannot place", () => {
    const collider = buildCollider([block(0, 1, 0, 1, 0, 1)]);
    assert.equal(openestYaw(collider, [NaN, EYE, 0], 1.25, null), 1.25);
  });
});

describe("the white walk view: the file's lamps are in candela", () => {
  const exported = (watts) => (watts * 683) / (4 * Math.PI);

  it("brings each lamp back to its watts, the scale the viewer's rig is lit in", () => {
    // The live numbers from a generated model: an 18 W table lamp arrived as
    // 978.3 cd and a 35 W floor lamp as 1902.3 cd, against a sun of 1.15.
    const root = new THREE.Group();
    const room = new THREE.Group();
    const table = new THREE.PointLight(0xffffff, exported(18));
    const floor = new THREE.SpotLight(0xffffff, exported(35));
    const sun = new THREE.DirectionalLight(0xffffff, 1.15);
    room.add(table, floor);
    root.add(room, sun);

    assert.ok(Math.abs(table.intensity - 978.3) < 0.1, `as filed: ${table.intensity}`);
    assert.equal(toViewerLightUnits(root), 2, "point and spot lights only");
    assert.ok(Math.abs(table.intensity - 18) < 1e-9, `table lamp ${table.intensity}`);
    assert.ok(Math.abs(floor.intensity - 35) < 1e-9, `floor lamp ${floor.intensity}`);
    assert.equal(sun.intensity, 1.15, "directional light is left in lux");
    assert.ok(Math.abs(CANDELA_PER_VIEWER_UNIT - 54.35) < 0.01);
  });

  it("converts once: the same scene passed through twice keeps its lamps", () => {
    const root = new THREE.Group();
    const lamp = new THREE.PointLight(0xffffff, exported(20));
    root.add(lamp);
    toViewerLightUnits(root);
    toViewerLightUnits(root);
    assert.ok(Math.abs(lamp.intensity - 20) < 1e-9, `after two passes: ${lamp.intensity}`);
  });
});

describe("camera persistence", () => {
  it("finds a saved pose again after the desktop backend moves to a new port", () => {
    const a = cameraStorageKey("http://127.0.0.1:50814/api/projects/abc/model.glb");
    const b = cameraStorageKey("http://127.0.0.1:64077/api/projects/abc/model.glb");
    assert.equal(a, b);
  });

  it("still keeps different models and different jobs apart", () => {
    assert.notEqual(
      cameraStorageKey("http://127.0.0.1:1/api/projects/a/model.glb"),
      cameraStorageKey("http://127.0.0.1:1/api/projects/b/model.glb"),
    );
    assert.notEqual(
      cameraStorageKey("http://h/output/model.glb?job=1"),
      cameraStorageKey("http://h/output/model.glb?job=2"),
    );
  });
});

describe("repeated falls", () => {
  it("respawns after the first fall and flies after the second, so a fall is never a loop", () => {
    const { afterFallingOut } = require("../.test-build/viewer/lib/viewer/spawn.js");
    assert.equal(afterFallingOut(1), "respawn");
    assert.equal(afterFallingOut(2), "fly");
    assert.equal(afterFallingOut(5), "fly");
  });
});

describe("furniture is not solid (the primitive split)", () => {
  const { classifyNode } = require("../.test-build/viewer/lib/viewer/classify.js");
  const COLLIDING = new Set(["wall", "floor", "roof", "structure", "opening", "unknown"]);

  // How GLTFLoader delivers a two-material sofa: a tagged group, untagged meshes.
  const group = { archx3d_kind: "furniture", archx3d_room: "r13", archx3d_id: "sofa_0" };

  it("a mesh inherits its kind from the tagged group glTF split it out of", () => {
    const c = classifyNode({
      name: "sofa_r13__proc_sofa_0Mesh_1",
      userData: {},
      ancestors: ["sofa_r13__proc_sofa_0", "Scene"],
      ancestorData: [group, {}],
    });
    assert.equal(c.kind, "furniture");
    assert.equal(COLLIDING.has(c.kind), false, "a sofa must not stop the walk camera");
  });

  it("inherits the room and object ids too, so per-room isolation includes every part", () => {
    const c = classifyNode({ name: "x_Mesh", userData: {}, ancestorData: [group] });
    assert.equal(c.roomId, "r13");
    assert.equal(c.objectId, "sofa_0");
  });

  it("a mesh's own metadata still wins over its parent's", () => {
    const c = classifyNode({
      name: "Walls",
      userData: { archx3d_kind: "wall" },
      ancestorData: [group],
    });
    assert.equal(c.kind, "wall");
  });

  it("without ancestor data it still falls back as before — the old behaviour, documented", () => {
    const c = classifyNode({ name: "sofa_r13__proc_sofa_0Mesh_1", userData: {}, ancestors: ["sofa_r13__proc_sofa_0"] });
    assert.equal(c.kind, "unknown");
  });
});


// ---------------------------------------------------------------------------
// Outside the building
// ---------------------------------------------------------------------------

describe("stepping outside: there is ground", () => {
  const { terrainFor } = require("../.test-build/viewer/lib/viewer/collider.js");

  // One room on a slab, with nothing around it — a building as the generator
  // makes one: no terrain, no site.
  const meshes = () => [slab(0, 6, 0, 5, 0)];
  const box = { min: [0, -SLAB, -5], max: [6, 3, 0] };

  it("without terrain, walking off the slab falls out of the model", () => {
    const collider = buildCollider(meshes());
    const { y } = stand(collider, [9, EYE, -2.5], 3); // 3 m beyond the slab edge
    assert.ok(hasFallenOut(y, box), `expected a fall, ended at y=${y}`);
  });

  it("with terrain, the same step lands on the ground beside the building", () => {
    const collider = buildCollider(meshes(), terrainFor(box));
    const { y, lowest } = stand(collider, [9, EYE, -2.5], 3);
    // Standing on ground at the level of the slab's underside.
    assert.ok(Math.abs(y - (-SLAB + EYE)) < 0.05, `eye at ${y}`);
    assert.ok(lowest > -SLAB + EYE - 0.1, "never dropped below the ground");
    assert.equal(hasFallenOut(y, box), false);
  });

  it("the ground is where the floor probe looks for it, far from the building too", () => {
    const collider = buildCollider(meshes(), terrainFor(box));
    for (const [x, z] of [[9, -2.5], [-20, 14], [40, -40]]) {
      const ground = collider.groundBelow(x, z, 2);
      assert.ok(ground !== null && Math.abs(ground - -SLAB) < 1e-6, `at ${x},${z}: ${ground}`);
    }
    // On the slab the floor is still the slab, not the ground under it.
    assert.ok(Math.abs(collider.groundBelow(3, -2.5, 2) - 0) < 1e-6);
  });

  it("the building's own floors are untouched by it", () => {
    const { collider: bare } = g5Building();
    const g5 = g5Building();
    const withGround = buildCollider(
      [slab(0, 10, 0, 4, 0), slab(0, 4, 4, 12, 0), slab(0, 10, 0, 12, 3), slab(0, 10, 0, 12, 6)],
      terrainFor(g5.box),
    );
    for (const [x, z, from] of [[2, -2, 1.6], [2, -8, 1.6], [7, -8, 4.6]]) {
      assert.equal(withGround.groundBelow(x, z, from), bare.groundBelow(x, z, from));
    }
    // And the void that caused G5 now has ground a slab's depth below it,
    // instead of nothing at all.
    assert.equal(bare.groundBelow(7, -8, 1.6, 2.4), null);
    assert.ok(Math.abs(withGround.groundBelow(7, -8, 1.6, 2.4) - -SLAB) < 1e-6);
  });

  it("covers far more than the building, and sits at its lowest point", () => {
    const terrain = terrainFor({ min: [0, -0.12, -40], max: [30, 9, 0] });
    assert.equal(terrain.y, -0.12);
    assert.deepEqual(terrain.centre, [15, -20]);
    assert.ok(terrain.halfSize >= 160);
    assert.ok(terrainFor(box).halfSize >= 60, "a small building still gets a wide site");
  });

  it("a malformed terrain is ignored rather than breaking the collider", () => {
    const collider = buildCollider(meshes(), { y: NaN, centre: [0, 0], halfSize: 10 });
    assert.ok(collider !== null);
    assert.equal(collider.groundBelow(9, -2.5, 2), null);
  });
});

describe("the colour of outside follows the lighting", () => {
  const { skyPalette, DAY_SKY_INTENSITY } = require("../.test-build/viewer/lib/viewer/sky.js");
  const luma = ([r, g, b]) => 0.2126 * r + 0.7152 * g + 0.0722 * b;
  const day = { sunEnabled: true, sunElevation: 50, sunIntensity: 1.15, skyIntensity: DAY_SKY_INTENSITY, skyTemperature: 6800 };

  it("a day sky is bright and blue overhead, pale at the horizon", () => {
    const p = skyPalette(day);
    assert.ok(p.daylight > 0.99);
    assert.ok(p.zenith[2] > p.zenith[0] + 0.3, "blue overhead");
    assert.ok(luma(p.horizon) > luma(p.zenith), "paler toward the horizon");
    assert.ok(luma(p.ground) > 0.3 && luma(p.ground) < luma(p.horizon));
  });

  it("night is dark everywhere, whatever the sun slider was left at", () => {
    const p = skyPalette({ ...day, sunEnabled: false, skyIntensity: 0.021 });
    for (const colour of [p.zenith, p.horizon, p.ground]) assert.ok(luma(colour) < 0.3, String(colour));
    assert.ok(luma(p.zenith) < 0.15);
  });

  it("a low sun warms the horizon; no sun, no warmth", () => {
    const noon = skyPalette(day);
    const dusk = skyPalette({ ...day, sunElevation: 6 });
    assert.ok(dusk.horizon[0] - dusk.horizon[2] > noon.horizon[0] - noon.horizon[2] + 0.2);
    const sunOff = skyPalette({ ...day, sunElevation: 6, sunEnabled: false });
    assert.deepEqual(sunOff.horizon, noon.horizon);
  });

  it("overcast loses the blue but keeps the light", () => {
    const clear = skyPalette(day);
    const cloud = skyPalette({ ...day, sunIntensity: 0.3, skyTemperature: 8500 });
    assert.ok(cloud.zenith[2] - cloud.zenith[0] < clear.zenith[2] - clear.zenith[0]);
    assert.ok(luma(cloud.zenith) > luma(clear.zenith) - 0.05);
  });

  it("survives nonsense without producing a colour out of range", () => {
    for (const bad of [NaN, -5, Infinity, 1e9]) {
      const p = skyPalette({ sunEnabled: true, sunElevation: bad, sunIntensity: bad, skyIntensity: bad, skyTemperature: bad });
      for (const colour of [p.zenith, p.horizon, p.ground]) {
        for (const channel of colour) assert.ok(channel >= 0 && channel <= 1, `${bad}: ${colour}`);
      }
    }
  });
});

describe("stairs", () => {
  // As the generator builds them: a dog-leg of 2 x 9 treads and a half landing,
  // each tread a solid carried 150 mm below its riser, up through an opening in
  // the floor above. 1.2 m flights, 0.3 m going, 3.375 m from floor to floor.
  const RISERS = 20;
  const RISE = 3.375;
  const riser = RISE / RISERS;
  const block = (x0, x1, y0, y1, bottom, top) => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(x1 - x0, top - bottom, y1 - y0));
    mesh.position.set((x0 + x1) / 2, (bottom + top) / 2, -(y0 + y1) / 2);
    mesh.updateMatrixWorld(true);
    return mesh;
  };
  const solids = [
    slab(-3, 6, -4, 5, 0),
    slab(-3, 6, -4, 0, RISE),
    block(-0.2, 0, 0, 3.9, 0, RISE),
    block(2.7, 2.9, 0, 3.9, 0, RISE),
    block(-0.2, 2.9, 3.9, 4.1, 0, RISE),
    block(0, 2.7, 2.7, 3.9, 9 * riser, 10 * riser),
  ];
  const path = [[0.6, -1]];
  const tread = (x, y0, n) => {
    solids.push(block(x, x + 1.2, y0, y0 + 0.3, Math.max(0, (n - 1) * riser - 0.15), n * riser));
    path.push([x + 0.6, y0 + 0.15]);
  };
  for (let i = 0; i < 9; i += 1) tread(0, i * 0.3, i + 1);
  path.push([0.6, 3.3], [2.1, 3.3]);
  for (let i = 0; i < 9; i += 1) tread(1.5, 2.4 - i * 0.3, i + 11);
  path.push([2.1, -1]);

  const walk = (route, from) => {
    const collider = buildCollider(solids);
    const eye = new THREE.Vector3(route[0][0], from + EYE + 0.05, -route[0][1]);
    const velocity = new THREE.Vector3();
    let grounded = false;
    let next = 1;
    for (let frame = 0; frame < 60 * 40 && next <= route.length; frame += 1) {
      const [x, y] = route[Math.min(next, route.length - 1)];
      const to = new THREE.Vector3(x - eye.x, 0, -y - eye.z);
      if (to.length() < 0.12) next += 1;
      to.setLength(Math.min(1.4, to.length() * 10));
      velocity.set(
        to.x,
        integrateVertical(velocity.y, 1 / 60, {
          grounded, jumpRequested: false, jumpEnabled: false, gravityEnabled: true,
        }),
        to.z,
      );
      grounded = collider.resolve(eye, velocity, 1 / 60, { height: EYE, gravity: true }).grounded;
    }
    assert.ok(next > route.length, `stopped on the way to point ${next} of ${route.length}`);
    return eye.y - EYE;
  };

  it("can be walked up to the next floor", () => {
    assert.ok(Math.abs(walk(path, 0) - RISE) < 0.03);
  });

  it("and back down", () => {
    assert.ok(Math.abs(walk([...path].reverse(), RISE)) < 0.03);
  });
});
