/**
 * Doors and windows that move: where they go, what they block, and that they
 * never trap anyone.
 *
 * Every case runs on `fixtures/openingsGlb.cjs`, a two-storey building written
 * to the generator's contract, read with the real loader and walked with the
 * real collider. Its plan is drawn at the top of that file; the positions
 * expected below are worked out from it by hand.
 */

const assert = require("node:assert/strict");
const { before, beforeEach, describe, it } = require("node:test");
const THREE = require("three");

const { building, large } = require("./fixtures/openingsGlb.cjs");
const { CAPSULE, buildCollider } = require("../.test-build/viewer/lib/viewer/collider.js");
const { batchLeaves, drawnTriangles } = require("../.test-build/viewer/lib/viewer/openingBatches.js");
const { INACTIVE_LAYER } = require("../.test-build/viewer/lib/viewer/layers.js");
const { integrateVertical } = require("../.test-build/viewer/lib/viewer/movement.js");
const { parseManifest } = require("../.test-build/viewer/lib/viewer/manifest.js");
const {
  ClickGesture,
  OPENING_SECONDS,
  findOpenings,
  leafPose,
  openingName,
  openingsByStorey,
  readMotion,
} = require("../.test-build/viewer/lib/viewer/openings.js");

const EYE = 1.65;
const DT = 1 / 60;

let loader;
before(async () => {
  const { GLTFLoader } = await import("three/examples/jsm/loaders/GLTFLoader.js");
  loader = new GLTFLoader();
});

/** Load a GLB the way `useGLTFModel` does, with a collider over what does not move. */
async function open(glb) {
  const bytes = glb.buffer.slice(glb.byteOffset, glb.byteOffset + glb.byteLength);
  const { scene } = await loader.parseAsync(bytes, "");
  const openings = findOpenings(scene);
  const leaves = batchLeaves(scene, openings);
  const fixed = [];
  scene.traverse((object) => {
    if (object.isMesh && !leaves.moving.has(object)) fixed.push(object);
  });
  const find = (id, level = 0) => openings.list.find((o) => o.key === `0|${level}|${id}`);
  return { scene, openings, leaves, fixed, find, collider: buildCollider(fixed, null, openings) };
}

/** The far bottom corner of a leaf, in the world. */
function freeEdge(opening, n = 0) {
  const leaf = opening.leaves[n];
  return new THREE.Vector3(leaf.width, 0, 0).applyMatrix4(leaf.node.matrixWorld);
}

function near(actual, [x, y, z], what) {
  const off = Math.hypot(actual.x - x, actual.y - y, actual.z - z);
  assert.ok(off < 1e-4, `${what}: expected ${[x, y, z]}, got ${actual.toArray()}`);
}

function body(eye) {
  return {
    top: new THREE.Vector3(eye.x, eye.y - CAPSULE.radius, eye.z),
    bottom: new THREE.Vector3(eye.x, eye.y - EYE + CAPSULE.radius, eye.z),
    radius: CAPSULE.radius,
  };
}

/** Run everything for a while; the walker stands still unless given a velocity. */
function run({ openings, collider }, seconds, eye = null, velocity = [0, 0]) {
  const v = new THREE.Vector3();
  let grounded = false;
  let furthest = 0;
  for (let t = 0; t < seconds; t += DT) {
    openings.tick(DT, eye && body(eye));
    if (!eye) continue;
    v.set(velocity[0], integrateVertical(v.y, DT, {
      grounded, jumpRequested: false, jumpEnabled: false, gravityEnabled: true,
    }), velocity[1]);
    const wanted = eye.clone().addScaledVector(v, DT);
    grounded = collider.resolve(eye, v, DT, { height: EYE, gravity: true }).grounded;
    furthest = Math.max(furthest, Math.hypot(eye.x - wanted.x, eye.z - wanted.z));
  }
  return furthest;
}

const standing = (x, y, storey = 0) => new THREE.Vector3(x, storey * 3 + EYE, -y);

// ---------------------------------------------------------------------------

describe("moving leaves — reading the file", () => {
  it("finds each opening once, with the storeys kept apart", async () => {
    const { openings, find } = await open(building());
    assert.equal(openings.list.length, 7);
    assert.equal(find("front").leaves.length, 2, "a double door is one opening");
    assert.notEqual(find("mid", 0), find("mid", 1), "the same id on two storeys is two doors");
    assert.equal(find("sash").part, "window_sash");
    assert.equal(find("sash").assumed, true);
    assert.equal(find("mid").assumed, false);
  });

  it("leaves a leaf shut when the file does not say how it moves", () => {
    assert.equal(readMotion({ archx3d_motion: "swing" }), null);
    assert.equal(readMotion({ archx3d_motion: "swing", archx3d_open_angle: "90" }), null);
    assert.equal(readMotion({ archx3d_motion: "swing", archx3d_open_angle: NaN }), null);
    assert.equal(readMotion({ archx3d_motion: "fold", archx3d_open_angle: 90 }), null);
    assert.equal(readMotion({}), null);
  });

  it("finds nothing in an older file, and changes nothing in it", () => {
    const scene = new THREE.Group();
    const doors = new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshStandardMaterial());
    doors.name = "DoorLeaves";
    doors.userData = { archx3d_kind: "unknown" };
    scene.add(doors);
    const openings = findOpenings(scene);
    const { replaced, moving } = batchLeaves(scene, openings);
    assert.equal(openings.list.length + replaced.size + moving.size, 0);
    assert.deepEqual(scene.children, [doors]);
    assert.equal(doors.layers.mask, 1);
  });

  it("names each by the rooms it joins, storey by storey", async () => {
    const { scene, openings, find } = await open(building());
    const { rooms } = parseManifest(scene.userData);
    const name = (opening) => openingName(opening, rooms, -0.12);
    assert.deepEqual(name(find("mid", 0)), { type: "Door", place: "Kitchen to Living Room" });
    assert.match(name(find("mid", 1)).place, /Bedroom/);
    assert.deepEqual(name(find("front")), { type: "Double door", place: "Living Room" });
    assert.deepEqual(name(find("patio")), { type: "Sliding door", place: "Kitchen" });
    assert.deepEqual(name(find("garage")), { type: "Overhead door", place: "Living Room" });
    assert.deepEqual(name(find("sash")), { type: "Window", place: "Living Room" });
    assert.deepEqual(openingsByStorey(openings.list).map((s) => [s.label, s.openings.length]),
      [["Level 1", 6], ["Level 2", 1]]);
  });
});

describe("moving leaves — where they go", () => {
  it("turns about the hinge from a rest that is itself turned", () => {
    // At rest 30° round, 2 m up. Opening 90° more points the leaf at 120°:
    // (cos 120°, -sin 120°) in x and z, for a leaf 1 m wide.
    const rest = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), Math.PI / 6);
    const hinge = new THREE.Vector3(3, 2, -4);
    const p = new THREE.Vector3();
    const q = new THREE.Quaternion();
    const edge = (open, motion) => {
      leafPose(hinge, rest, motion, open, p, q);
      return new THREE.Vector3(1, 0, 0).applyQuaternion(q).add(p);
    };
    const swing = readMotion({ archx3d_motion: "swing", archx3d_open_angle: 90 });
    near(edge(0, swing), [3 + 0.8660254, 2, -4 - 0.5], "closed");
    near(edge(1, swing), [3 - 0.5, 2, -4 - 0.8660254], "open");
    // The other hand: 30° - 90° = -60°.
    const other = readMotion({ archx3d_motion: "swing", archx3d_open_angle: -90 });
    near(edge(1, other), [3 + 0.5, 2, -4 + 0.8660254], "opens the other way");
    // Sliding 2 m back along itself: from 1 m out to 1 m behind the hinge.
    const slide = readMotion({ archx3d_motion: "slide", archx3d_slide_m: -2 });
    near(edge(1, slide), [3 - 0.8660254, 2, -4 + 0.5], "slides along the wall");
    const lift = readMotion({ archx3d_motion: "overhead", archx3d_lift_m: 2.5 });
    near(edge(1, lift), [3 + 0.8660254, 4.5, -4 - 0.5], "lifts straight up when no tilt is given");
    const flat = readMotion({ archx3d_motion: "overhead", archx3d_lift_m: 2.5, archx3d_tilt_deg: 0 });
    near(edge(1, flat), [3 + 0.8660254, 4.5, -4 - 0.5], "and when it is zero");
  });

  it("tips an overhead door up and over, its top edge never above the head", () => {
    // A leaf 2 m tall, its foot at (3, 2, -4), resting 30° round, so local +Z is
    // (sin 30°, 0, cos 30°) = (0.5, 0, 0.8660254). Half way the tilt is 45°:
    // the foot has risen 2 (1 - cos 45°) = 0.5857864 and the top edge has gone
    // 2 sin 45° = 1.4142136 along local ±Z. Open, those are 2 and 2.
    const rest = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), Math.PI / 6);
    const foot = new THREE.Vector3(3, 2, -4);
    const expected = {
      90: [
        [0, [3, 2, -4], [3, 4, -4]],
        [0.5, [3, 2.5857864, -4], [3.7071068, 4, -2.7752551]],
        [1, [3, 4, -4], [4, 4, -2.2679492]],
      ],
      "-90": [
        [0, [3, 2, -4], [3, 4, -4]],
        [0.5, [3, 2.5857864, -4], [2.2928932, 4, -5.2247449]],
        [1, [3, 4, -4], [2, 4, -5.7320508]],
      ],
    };
    const p = new THREE.Vector3();
    const q = new THREE.Quaternion();
    for (const [tilt, poses] of Object.entries(expected)) {
      const motion = readMotion({
        archx3d_motion: "overhead", archx3d_lift_m: 2, archx3d_tilt_deg: Number(tilt),
      });
      for (const [open, bottom, top] of poses) {
        leafPose(foot, rest, motion, open, p, q);
        near(p, bottom, `bottom edge at ${open}, ${tilt}°`);
        near(new THREE.Vector3(0, 2, 0).applyQuaternion(q).add(p), top, `top edge at ${open}, ${tilt}°`);
      }
    }
  });

  it("puts every kind where the plan says, in the loaded building", async () => {
    const model = await open(building());
    const { openings, find } = model;
    // mid: hinge at plan (5, 3.55), running north, leaf 0.8 m.
    near(freeEdge(find("mid")), [5, 0, -4.35], "mid closed");
    openings.setAll(true);
    run(model, 1);
    near(freeEdge(find("mid")), [4.2, 0, -3.55], "mid opens west");
    near(freeEdge(find("mid", 1)), [5.8, 3, -3.55], "mid upstairs opens east");
    near(freeEdge(find("front"), 0), [1.55, 0, -0.7], "front, left leaf, inward");
    near(freeEdge(find("front"), 1), [2.95, 0, -0.7], "front, right leaf, inward");
    near(freeEdge(find("patio")), [10, 0, -3.25], "patio slides north 1.1 m");
    // garage: 2.05 m tall in the west wall, laid flat at the head, reaching in.
    const garage = find("garage").leaves[0];
    near(freeEdge(find("garage")), [0, 2.05, -4.65], "garage, foot at the head of the doorway");
    near(new THREE.Vector3(0, 2.05, 0).applyMatrix4(garage.node.matrixWorld), [2.05, 2.05, -6.95],
      "garage, top edge indoors");
    // sash: hinge (2.95, 8) facing west, 0.9 m, turned to plan angle 110°.
    near(freeEdge(find("sash")), [2.95 - 0.307818, 0.95, -8.845723], "sash opens outward");
    // bath: hinge 1.05 m along a wall at 30° from (6, 5), leaf 0.5 m, to 120°.
    near(freeEdge(find("bath")), [6.659327, 0, -5.958013], "bath, in the angled wall");
  });

  it("comes back to exactly where it began, however often", async () => {
    const model = await open(building());
    const { openings } = model;
    const rest = openings.list.flatMap((o) => o.leaves.map((l) => l.node.matrixWorld.toArray()));
    for (let i = 0; i < 20; i += 1) {
      openings.setAll(i % 2 === 0);
      run(model, i % 3 ? 1 : 0.2); // some turned back half way
    }
    openings.setAll(false);
    run(model, 1);
    assert.deepEqual(openings.list.flatMap((o) => o.leaves.map((l) => l.node.matrixWorld.toArray())), rest);
  });

  it("stops asking for frames when the last leaf stops", async () => {
    const { openings, find } = await open(building());
    assert.equal(openings.tick(DT, null), false, "nothing moving, nothing to draw");
    openings.toggle(find("mid"));
    let frames = 0;
    while (openings.tick(DT, null)) frames += 1;
    assert.ok(Math.abs(frames * DT - OPENING_SECONDS) < 0.05, `ran ${frames * DT} s`);
    assert.equal(openings.tick(DT, null), false);
  });

  it("goes straight there for someone who asked for less motion", async () => {
    const { openings, find } = await open(building());
    openings.toggle(find("mid"));
    assert.equal(openings.tick(Infinity, null), false);
    near(freeEdge(find("mid")), [4.2, 0, -3.55], "open in one frame");
  });
});

describe("moving leaves — drawing them", () => {
  it("draws every leaf in a handful of calls, each where its node is", async () => {
    const { openings, leaves } = await open(large());
    assert.equal(openings.list.length, 500);
    const batches = [...leaves.moving].filter((m) => m.isBatchedMesh);
    // Sash and glass, panel and handle: four materials.
    assert.equal(batches.length, 4);
    assert.equal(leaves.replaced.size, 1000);
    for (const mesh of leaves.replaced) assert.equal(mesh.layers.mask, (1 << INACTIVE_LAYER) >>> 0);
    // 24 triangles to a handle, 12 to a panel and a pane, 48 to a sash.
    assert.equal(batches.reduce((sum, b) => sum + drawnTriangles(b), 0), 240 * 36 + 260 * 60);

    openings.setAll(true);
    openings.tick(Infinity, null);
    const drawn = new Set();
    const m = new THREE.Matrix4();
    const round = (matrix) => matrix.elements.map((e) => (Math.round(e * 1e3) + 0) / 1e3).join();
    for (const batch of batches) {
      for (let i = 0; i < batch.instanceCount; i += 1) drawn.add(round(batch.getMatrixAt(i, m)));
      // Culled as one object, so its bounds must hold every leaf wherever it is.
      const { center, radius } = batch.boundingSphere;
      for (let i = 0; i < batch.instanceCount; i += 1) {
        const part = batch.getBoundingSphereAt(batch.getGeometryIdAt(i), new THREE.Sphere());
        part.applyMatrix4(batch.getMatrixAt(i, m));
        assert.ok(center.distanceTo(part.center) + part.radius <= radius + 1e-6);
      }
    }
    for (const mesh of leaves.replaced) assert.ok(drawn.has(round(mesh.matrixWorld)));
  });
});

describe("moving leaves — walking", () => {
  let model;
  beforeEach(async () => {
    model = await open(building());
  });

  it("a shut door is a wall, and an open one is a way through", () => {
    const eye = standing(4, 4);
    run(model, 3, eye, [1.4, 0]);
    assert.ok(eye.x < 5 - 0.25, `stopped at the door, at x=${eye.x}`);

    model.openings.toggle(model.find("mid"));
    run(model, 3, eye, [1.4, 0]);
    assert.ok(eye.x > 6, `walked through, to x=${eye.x}`);
  });

  it("every kind of door lets you out, on both storeys, at a run", () => {
    model.openings.setAll(true);
    run(model, 1);
    const walks = [
      ["front", standing(2.25, 1.5), [0, 3.5], (e) => e.z > 0.5],
      ["patio", standing(8.5, 1.6), [3.5, 0], (e) => e.x > 10.5],
      ["garage", standing(1.5, 5.8), [-3.5, 0], (e) => e.x < -0.5],
      ["mid upstairs", standing(3.5, 4, 1), [3.5, 0], (e) => e.x > 6],
      // Along the normal of the 30° wall: plan (sin 30°, -cos 30°).
      ["bath, 0.5 m wide", standing(6.476, 6.783), [0.7, 1.212], (e) => e.z > -5.1],
    ];
    for (const [name, eye, velocity, through] of walks) {
      run(model, 1.5, eye, velocity);
      assert.ok(through(eye), `${name}: ended at ${eye.toArray()}`);
    }
  });

  it("an open door blocks nothing, not even its own leaf", () => {
    model.openings.toggle(model.find("mid"));
    run(model, 1);
    // The leaf stands at plan y = 3.55 from x = 4.2 to 5.
    const eye = standing(4.6, 2.5);
    run(model, 1.5, eye, [0, -1.4]);
    assert.ok(eye.z < -4.4, `walked past it, to z=${eye.z}`);
  });

  it("an overhead door open above you neither blocks nor traps", () => {
    const { openings, find } = model;
    const garage = find("garage");
    openings.toggle(garage);
    run(model, 1);
    // In from outside, under the whole depth of the leaf, and across beneath it.
    const eye = standing(-1.5, 5.8);
    run(model, 1.5, eye, [1.4, 0]);
    assert.ok(eye.x > 0.5 && eye.x < 0.7, `freely, to x=${eye.x}`);
    assert.ok(run(model, 1, eye, [0.7, 0.7]) < 1e-3, "nothing in the way under it");

    // Shut with someone in the doorway: it waits. Under the leaf but clear of
    // the doorway: it comes down in front of them and leaves them be.
    const between = standing(0, 5.8);
    openings.toggle(garage);
    run(model, 1, between);
    assert.equal(garage.waiting, true);
    const inside = standing(0.6, 5.8);
    assert.ok(run(model, 1.5, inside) < 1e-3, "not pushed");
    assert.equal(garage.progress, 0);
    assert.equal(garage.solid, true);
    run(model, 2, inside, [1.4, 0]);
    assert.ok(inside.x > 3, `free to walk away, x=${inside.x}`);
  });

  it("waits for someone in the doorway, then closes behind them", () => {
    const { openings, find } = model;
    const mid = find("mid");
    openings.toggle(mid);
    run(model, 1);
    const eye = standing(5, 4);
    openings.toggle(mid);

    const pushed = run(model, 3, eye);
    assert.equal(mid.waiting, true);
    assert.equal(mid.solid, false);
    assert.equal(mid.progress, 1, "it has not moved");
    assert.ok(pushed < 1e-3, `pushed ${pushed} m`);
    near(eye, [5, eye.y, -4], "nobody moved them");

    run(model, 1, eye, [1.4, 0]);
    run(model, 1, eye);
    assert.equal(mid.waiting, false);
    assert.equal(mid.progress, 0);
    assert.equal(mid.solid, true, "and is a wall again");
    assert.ok(eye.x > 5.28, `on the side they left by, x=${eye.x}`);
  });

  it("never moves a walker it closes on, wherever they stand", () => {
    // Every point of a grid through and around the doorway, the door closing
    // at once. Being shoved would show as a jump; being shut in, as no way out.
    const { openings, find } = model;
    const mid = find("mid");
    for (let x = 4; x <= 6.01; x += 0.1) {
      for (let y = 3.85; y <= 4.16; y += 0.1) {
        openings.setAll(true);
        run(model, 1);
        const eye = standing(x, y);
        // Settle first: standing against a jamb is the wall's business.
        run(model, 0.3, eye);
        openings.toggle(mid);
        const pushed = run(model, 2, eye);
        assert.ok(pushed < 5e-3, `pushed ${pushed} m at ${x}, ${y}`);
        const away = x < 5 ? -1 : 1;
        run(model, 1, eye, [away * 1.4, 0]);
        assert.ok((eye.x - 5) * away > 0.6, `stuck at ${eye.x} from ${x}, ${y}`);
        run(model, 1, eye);
        assert.equal(mid.solid, true);
      }
    }
  });

  it("lets out someone who was put inside a shut door", () => {
    // A camera position remembered from when the door stood open.
    const eye = standing(5, 4);
    run(model, 0.5, eye);
    near(eye, [5, eye.y, -4], "not thrown out");
    run(model, 1, eye, [-1.4, 0]);
    assert.ok(eye.x < 4.2, `walked out, to x=${eye.x}`);
    run(model, 2, eye, [1.4, 0]);
    assert.ok(eye.x < 4.75, "and then it is shut to them");
  });

  it("does not see through a shut door, and does through an open one", () => {
    const see = () => model.collider.clearance(4, EYE, -4, 1, 0, 5);
    assert.ok(Math.abs(see() - 0.98) < 1e-3);
    model.openings.toggle(model.find("mid"));
    run(model, 1);
    assert.ok(see() > 4.5);
  });
});

describe("moving leaves — pointing at them", () => {
  const ray = (from, to) =>
    new THREE.Ray(from.clone(), to.clone().sub(from).normalize());
  const clear = () => false;

  it("reaches 2 m and no further, and not through a wall", async () => {
    const model = await open(building());
    const door = new THREE.Vector3(5, 1.2, -4);
    const pick = (x) => {
      const from = new THREE.Vector3(x, 1.2, -4);
      return model.openings.pick(ray(from, door), 2, (d) => model.collider.blocks(ray(from, door), d - 0.06));
    };
    assert.equal(pick(3.5)?.opening, model.find("mid"));
    assert.equal(pick(2.5), null, "too far");
    // From beside the bath wall, the far side of it.
    const from = new THREE.Vector3(6.3, 1.2, -5.6);
    const blocked = model.openings.pick(ray(from, new THREE.Vector3(5, 1.2, -4)), 10,
      (d) => model.collider.blocks(ray(from, new THREE.Vector3(5, 1.2, -4)), d - 0.06));
    assert.equal(blocked?.opening, model.find("mid"), "a clear diagonal is fine");
    const under = new THREE.Vector3(5, 4.2, -4);
    const through = new THREE.Vector3(5, 0.5, -4.01);
    assert.equal(model.openings.pick(ray(through, under), 10,
      (d) => model.collider.blocks(ray(through, under), d - 0.06))?.opening ?? null, null, "not through the ceiling");
  });

  it("closes a door whose leaf has gone, from its empty doorway", async () => {
    const model = await open(building());
    const garage = model.find("garage");
    const r = ray(new THREE.Vector3(1.5, 1, -5.8), new THREE.Vector3(0, 1, -5.8));
    assert.equal(model.openings.pick(r, 2, clear).opening, garage);
    model.openings.toggle(garage);
    run(model, 1);
    assert.equal(model.openings.pick(r, 2, (d) => model.collider.blocks(r, d - 0.06))?.opening, garage);
    // And by looking up at the leaf itself, flat overhead.
    const up = ray(new THREE.Vector3(1, 1.65, -5.8), new THREE.Vector3(1.2, 2.05, -5.8));
    assert.equal(model.openings.pick(up, 2, (d) => model.collider.blocks(up, d - 0.06))?.opening, garage);
    model.openings.toggle(garage);
    run(model, 1);
    assert.equal(garage.progress, 0);
  });

  it("holds an overhead door half open inside the bounds its batch is culled by", async () => {
    const model = await open(building());
    const garage = model.find("garage");
    const batches = [...model.leaves.moving].filter((m) => m.isBatchedMesh);
    const m = new THREE.Matrix4();
    model.openings.toggle(garage);
    while (model.openings.tick(DT, null)) {
      for (const mesh of garage.leaves[0].parts) {
        const world = mesh.matrixWorld.elements.map((e) => e.toFixed(5)).join();
        const drawn = batches.flatMap((b) => Array.from({ length: b.instanceCount }, (_, i) => [b, i]))
          .find(([b, i]) => b.getMatrixAt(i, m).elements.map((e) => e.toFixed(5)).join() === world);
        assert.ok(drawn, "the batch draws it where its node is");
        const box = new THREE.Box3().setFromObject(mesh);
        const { center, radius } = drawn[0].boundingSphere;
        for (const x of [box.min.x, box.max.x]) for (const y of [box.min.y, box.max.y]) {
          for (const z of [box.min.z, box.max.z]) {
            assert.ok(center.distanceTo(new THREE.Vector3(x, y, z)) <= radius + 1e-6);
          }
        }
      }
    }
  });

  it("prefers a leaf to an empty doorway in front of it", async () => {
    const model = await open(building());
    model.openings.toggle(model.find("mid"));
    run(model, 1);
    // Along y = 1.6 nothing is open; through mid's doorway the garage is shut.
    const r = ray(new THREE.Vector3(6, 1, -4.2), new THREE.Vector3(0, 1, -5.8));
    assert.equal(model.openings.pick(r, 20, clear).opening, model.find("garage"));
  });

  it("tells a click from a drag, a round trip and a pinch", () => {
    const g = new ClickGesture();
    g.down(1, 10, 10, 0);
    assert.equal(g.up(1, 12, 11), true, "a click may wobble");
    g.down(1, 10, 10, 0);
    g.move(1, 80, 10);
    assert.equal(g.up(1, 10, 10), false, "a drag that came back is still a drag");
    g.down(1, 10, 10, 2);
    assert.equal(g.up(1, 10, 10), false, "right button pans");
    g.down(1, 10, 10, 0);
    g.down(2, 50, 50, 0);
    assert.equal(g.up(1, 10, 10), false);
    assert.equal(g.up(2, 50, 50), false, "a pinch is not a click");
    g.down(1, 10, 10, 0);
    g.cancel(1);
    assert.equal(g.up(1, 10, 10), false);
    g.down(1, 10, 10, 0);
    assert.equal(g.up(1, 10, 10), true, "and it recovers");
  });
});
