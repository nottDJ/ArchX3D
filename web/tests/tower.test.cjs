/**
 * Tall buildings whose floors repeat a plan and share its meshes.
 *
 * Driven against a real GLB read by the real loader (`fixtures/openingsGlb.cjs`)
 * so that a mesh really is one geometry under many nodes.
 */

const assert = require("node:assert/strict");
const { before, describe, it } = require("node:test");
const THREE = require("three");

const { tower } = require("./fixtures/openingsGlb.cjs");
const lib = (name) => require(`../.test-build/viewer/lib/viewer/${name}.js`);
const { classifyNode } = lib("classify");
const { buildCollider, terrainFor } = lib("collider");
const { assignFloors, drawnOnFloor, floorAt, floorPlace, floorsOf, toggleFloor } = lib("floors");
const { INACTIVE_LAYER } = lib("layers");
const { parseManifest, roomAt } = lib("manifest");
const { batchLeaves } = lib("openingBatches");
const { findOpenings, openingElevation, openingName, openingsByStorey } = lib("openings");
const { planQuality } = lib("quality");
const { repeatGroups, repeatedDraws } = lib("repeats");
const { chooseWalkSpawn, interiorPoint, spawnCandidates } = lib("spawn");
const { datumOf } = lib("bounds");

const STOREY = 3;
const EYE = 1.6;

let GLTFLoader;
before(async () => {
  ({ GLTFLoader } = await import("three/examples/jsm/loaders/GLTFLoader.js"));
});

/** A model as the viewer holds it, without React: the pieces `buildIndex` joins. */
async function open(storeys, options) {
  const bytes = tower(storeys, options);
  const buffer = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
  const { scene } = await new Promise((resolve, reject) =>
    new GLTFLoader().parse(buffer, "", resolve, reject));
  const { rooms } = parseManifest(scene.userData);
  const openings = findOpenings(scene);
  const leaves = batchLeaves(scene, openings);
  const box = new THREE.Box3().setFromObject(scene);
  const extent = { min: box.min.toArray(), max: box.max.toArray() };
  const entries = [];
  scene.traverse((object) => {
    if (!object.isMesh || leaves.replaced.has(object)) return;
    const around = object.parent ? [object.parent] : [];
    const { kind } = classifyNode({
      name: object.name, userData: object.userData, isLight: false,
      ancestors: around.map((p) => p.name), ancestorData: around.map((p) => p.userData),
    }, extent);
    entries.push({ object, kind });
  });
  const floors = assignFloors(entries, rooms, extent.min[1]);
  const solids = entries
    .filter((e) => ["wall", "floor", "roof"].includes(e.kind) && !leaves.moving.has(e.object))
    .map((e) => e.object);
  const collider = (split = true) =>
    buildCollider(solids, terrainFor(extent), openings, split ? (m) => floors.of.get(m) : null);
  return { scene, rooms, openings, leaves, entries, floors, extent, collider };
}

// The loader takes the dots out of names.
const named = (entries, name) => entries.find((e) => e.object.name === name).object;

describe("floors of a tower", () => {
  it("shares one geometry between its floors and still tells them apart", async () => {
    const { entries, floors } = await open(10);
    const walls = entries.filter((e) => e.kind === "wall").map((e) => e.object);
    assert.equal(walls.length, 10);
    assert.equal(new Set(walls.map((w) => w.geometry)).size, 2, "the hall and the repeated plan");
    assert.equal(floors.list.length, 10);
    assert.deepEqual(floors.list.map((f) => f.elevation), Array.from({ length: 10 }, (_, n) => n * STOREY));
    for (const { object } of entries) {
      const level = /b1l(\d+)$/.exec(object.name) ?? /^table_(\d+)$/.exec(object.name);
      if (level) assert.equal(floors.of.get(object), Number(level[1]), object.name);
    }
  });

  it("keeps the roof over the top storey from being a storey", async () => {
    const { entries, floors } = await open(4);
    assert.equal(floors.list.length, 4);
    assert.equal(floors.of.get(named(entries, "Roof")), 3);
  });

  it("draws one floor alone, open from above", async () => {
    const { entries, floors } = await open(10);
    const drawn = entries.filter((e) => drawnOnFloor(floors, e.object, { mode: "only", floor: 4 }) && !e.object.isBatchedMesh)
      .map((e) => e.object.name).sort();
    assert.deepEqual(drawn, ["Floorb1l4", "Wallsb1l4", "table_4"]);
  });

  it("draws up to a floor with the ceilings below it in place", async () => {
    const { entries, floors } = await open(10);
    const drawn = entries.filter((e) => drawnOnFloor(floors, e.object, { mode: "up-to", floor: 2 }) && !e.object.isBatchedMesh)
      .map((e) => e.object.name);
    assert.equal(drawn.length, 3 * 4 - 1);
    assert.ok(drawn.includes("Ceilingb1l1") && !drawn.includes("Ceilingb1l2"));
    assert.ok(entries.every((e) => drawnOnFloor(floors, e.object, null)), "and everything when nothing is chosen");
  });

  it("goes back to the whole building when the same view is asked for again", () => {
    const only = toggleFloor(null, "only", 3);
    assert.deepEqual(only, { mode: "only", floor: 3 });
    assert.equal(toggleFloor(only, "only", 3), null);
    assert.deepEqual(toggleFloor(only, "up-to", 3), { mode: "up-to", floor: 3 });
  });

  it("frames a whole floor, not its largest room", async () => {
    const { floors } = await open(4);
    const place = floorPlace(floors.list[2]);
    assert.deepEqual([place.bounds_min, place.bounds_max, place.elevation], [[0, 0], [10, 8], 6]);
    assert.equal(floorPlace(undefined), null);
  });

  it("names floors as the drawing does when the file says how", () => {
    const at = (elevation, level_name) => ({ id: `${elevation}`, elevation, level_name, area_m2: 9 });
    assert.deepEqual(floorsOf([at(0, "Ground floor"), at(0.6, "Ground floor"), at(3, "First floor"), at(6)])
      .map((f) => [f.label, f.rooms.length]), [["Ground floor", 2], ["First floor", 1], ["Level 3", 1]]);
    assert.equal(floorAt([-3, 0, 3], -0.5), 0);
    assert.equal(floorAt([-3, 0, 3], 2.9), 1);
  });
});

describe("doors on repeated floors", () => {
  it("opens one floor's door and leaves the same door upstairs shut", async () => {
    const { openings, leaves, floors, rooms, extent } = await open(10);
    assert.equal(openings.list.length, 9);
    const storeys = openingsByStorey(openings.list, floors.list);
    assert.deepEqual(storeys.map((s) => [s.floor, s.openings.length]), Array.from({ length: 9 }, (_, n) => [n + 1, 1]));
    const [fourth, fifth] = [storeys[3].openings[0], storeys[4].openings[0]];
    const before = fifth.leaves[0].node.matrixWorld.toArray();
    openings.toggle(fourth);
    openings.tick(Infinity, null);
    assert.equal(fourth.progress, 1);
    assert.equal(fifth.progress, 0);
    assert.deepEqual(fifth.leaves[0].node.matrixWorld.toArray(), before);
    assert.equal(openingName(fifth, floors.list[5].rooms, extent.min[1]).place, "Bedroom to Living Room");
    assert.ok(rooms.length === 19 && leaves.moving.size > 0);
  });

  it("draws and offers the doors of the floors shown only", async () => {
    const { scene, openings, leaves, floors } = await open(10);
    const batch = scene.children.find((o) => o.isBatchedMesh);
    const bases = floors.list.map((f) => f.elevation);
    openings.shown = (o) => floorAt(bases, openingElevation(o)) === 6;
    leaves.show(openings.shown);
    const visible = Array.from({ length: batch.instanceCount }, (_, id) => batch.getVisibleAt(id));
    assert.equal(visible.filter(Boolean).length, 1);

    // Straight down through every floor, along the middle of the leaves.
    const ray = new THREE.Ray(new THREE.Vector3(3, 6 * STOREY + 1, -4), new THREE.Vector3(1, 0, 0));
    assert.equal(floorAt(bases, openingElevation(openings.pick(ray, 20, () => false).opening)), 6);
    ray.origin.y = 5 * STOREY + 1;
    assert.equal(openings.pick(ray, 20, () => false), null, "a door on a hidden floor");
  });
});

describe("collision in a tower", () => {
  it("keeps one tree for floors that are alike", async () => {
    const small = (await open(3)).collider();
    const tall = (await open(40)).collider();
    assert.equal(tall.triangleCount, small.triangleCount, "ten times the floors, the same triangles");
    // The hall, the top floor with its roof and the ground are one body; the
    // 38 floors between share a tree.
    assert.equal(tall.sections.length, 1 + 38);
    assert.equal(new Set(tall.sections.map((s) => s.bvh)).size, 2);
    const merged = (await open(40)).collider(false);
    assert.ok(merged.triangleCount > 10 * tall.triangleCount);
  });

  it("gives a floor with a wall of its own a tree of its own", async () => {
    const { collider } = await open(10, { odd: 6 });
    const built = collider();
    const lone = built.sections[0];
    assert.equal(lone.lift, 0);
    assert.equal(built.sections.length, 1 + 7);
    const at = (floor) => built.clearance(8.5, floor * STOREY + 1, -6, -1, 0, 20);
    assert.ok(Math.abs(at(6) - 1.3) < 1e-6, "the extra wall at x = 7.2");
    assert.ok(Math.abs(at(5) - 3.4) < 1e-6, "and only on that floor");
  });

  it("answers exactly as one merged tree does, on every floor", async () => {
    const { collider } = await open(12);
    const [split, merged] = [collider(true), collider(false)];
    for (let floor = 0; floor < 12; floor += 1) {
      const y = floor * STOREY + EYE;
      for (const [x, z] of [[2, -6], [8, -2], [5, -4], [0.6, -0.6]]) {
        const near = (a, b, what) => assert.ok(a === b || Math.abs(a - b) < 1e-5, `${what} on ${floor}: ${a} ${b}`);
        near(split.groundBelow(x, z, y), merged.groundBelow(x, z, y), "ground");
        near(split.clearance(x, y, z, 1, 0.3, 30), merged.clearance(x, y, z, 1, 0.3, 30), "clearance");
        const body = (c) => {
          const [eye, velocity] = [new THREE.Vector3(x, y, z), new THREE.Vector3(3, -2, 1)];
          for (let i = 0; i < 30; i += 1) c.resolve(eye, velocity.set(3, -2, 1), 1 / 60, { height: EYE, gravity: true });
          return eye;
        };
        const [a, b] = [body(split), body(merged)];
        // The solver pushes out of one triangle at a time, so where a body ends
        // up along a floor depends a little on the order they come in.
        near(a.y, b.y, "standing height");
        assert.ok(Math.hypot(a.x - b.x, a.z - b.z) < 0.1, `walker on ${floor}: ${a.toArray()} ${b.toArray()}`);
      }
    }
  });

  it("stands on the ninth floor, and is stopped by its walls and its shut door", async () => {
    const { collider, rooms, openings, extent } = await open(10);
    const body = collider();
    const room = rooms.find((r) => r.id === "a9");
    const eye = new THREE.Vector3(3.5, 9 * STOREY + EYE, -3.95);
    const walk = (steps) => {
      const velocity = new THREE.Vector3();
      for (let i = 0; i < steps; i += 1) {
        velocity.set(2, velocity.y - 9.8 / 60, 0);
        body.resolve(eye, velocity, 1 / 60, { height: EYE, gravity: true });
      }
    };
    walk(180);
    assert.ok(Math.abs(eye.y - (9 * STOREY + EYE)) < 0.05, `on the floor: ${eye.y}`);
    assert.ok(eye.x < 5, `stopped by the shut door: ${eye.x}`);
    assert.equal(roomAt(rooms, eye.x, -eye.z, eye.y - extent.min[1]).id, room.id);
    openings.toggle(openings.list.find((o) => o.key.includes("mid.9")));
    openings.tick(Infinity, null);
    walk(180);
    assert.ok(eye.x > 5.5, `through the open one: ${eye.x}`);
    assert.equal(roomAt(rooms, eye.x, -eye.z, eye.y - extent.min[1]).id, "b9");
  });

  it("puts a visitor on the floor of any storey's largest room", async () => {
    const { collider, floors, extent } = await open(10);
    const body = collider();
    for (const floor of floors.list) {
      const [x, y] = interiorPoint(floor.rooms[0]);
      const foot = extent.min[1] + floor.elevation;
      const { position, supported } = chooseWalkSpawn(
        [{ position: [x, foot + EYE, -y], roomId: floor.rooms[0].id }], body, EYE);
      assert.ok(supported, floor.label);
      assert.ok(Math.abs(position[1] - (floor.elevation + EYE)) < 1e-6, `${floor.label}: ${position[1]}`);
    }
  });
});

describe("a building with a basement", () => {
  const slab = (x0, y0, x1, y1, top) => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(x1 - x0, 0.12, y1 - y0));
    mesh.position.set((x0 + x1) / 2, top - 0.06, -(y0 + y1) / 2);
    mesh.updateMatrixWorld(true);
    return mesh;
  };
  const place = (id, elevation, x0, y0, x1, y1) => ({
    id, name: id, room_type: "room", area_m2: (x1 - x0) * (y1 - y0), ceiling_height: 2.8, elevation,
    bounds_min: [x0, y0], bounds_max: [x1, y1], polygon: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
  });
  // A cellar under half of the house, larger than any room above it.
  const rooms = [place("cellar", -3, 0, 0, 6, 8), place("hall", 0, 0, 0, 5, 8), place("study", 0, 5, 0, 12, 4)];
  const box = { min: [0, -3.12, -8], max: [12, 3, 0] };
  const solids = [slab(0, 0, 6, 8, -3), slab(0, 0, 12, 8, 0)];

  it("measures its rooms from the ground floor, not from the bottom of the model", () => {
    assert.ok(Math.abs(datumOf(box, rooms) + 0.12) < 1e-9);
    assert.equal(datumOf({ min: [0, -0.12, 0] }, [rooms[1]]), -0.12, "without one, nothing changes");
    assert.equal(roomAt(rooms, 2, 2, -3 + EYE - datumOf(box, rooms)).id, "cellar");
    assert.equal(roomAt(rooms, 2, 2, EYE - datumOf(box, rooms)).id, "hall");
  });

  it("is entered on the ground floor", () => {
    const candidates = spawnCandidates(rooms, box, EYE);
    assert.deepEqual(candidates.slice(0, 3).map((c) => c.roomId), ["hall", "study", "cellar"]);
    const { position } = chooseWalkSpawn(candidates, buildCollider(solids, terrainFor(box, rooms)), EYE);
    assert.ok(Math.abs(position[1] - EYE) < 1e-6, `${position[1]}`);
  });

  it("has ground around it at the level of its door, and none in the cellar", () => {
    const site = buildCollider(solids, terrainFor(box, rooms));
    assert.ok(Math.abs(site.groundBelow(20, -4, EYE) + 0.12) < 1e-6, "outside");
    const under = buildCollider([solids[0]], terrainFor(box, rooms));
    assert.ok(Math.abs(under.groundBelow(3, -4, EYE) + 3) < 1e-6, "down the cellar stairs");
  });
});

describe("drawing repeated floors together", () => {
  const count = (entries, skip) => entries.filter((e) => !skip.has(e.object)).length - repeatedDraws(entries, skip);

  it("costs what the drawn plans cost, not the floors", async () => {
    const [low, tall] = [await open(3), await open(40)];
    assert.equal(count(tall.entries, tall.leaves.moving), count(low.entries, low.leaves.moving));
    const meshes = tall.entries.filter((e) => !tall.leaves.moving.has(e.object)).length;
    assert.ok(meshes >= 160 && count(tall.entries, tall.leaves.moving) <= 6, `${meshes}`);
    // And the quality plan judges the draws, so a tower keeps its shadows.
    assert.equal(planQuality({ meshes: count(tall.entries, tall.leaves.moving), shadows: true, autoQuality: true }).shadows, true);
  });

  it("puts every instance exactly where its mesh is, and leaves the doors to their batch", async () => {
    const { entries, leaves, scene } = await open(10);
    scene.updateMatrixWorld(true);
    const groups = repeatGroups(entries, leaves.moving);
    const at = new THREE.Matrix4();
    let covered = 0;
    for (const { instances, meshes } of groups) {
      assert.equal(instances.count, meshes.length);
      assert.equal(instances.geometry, meshes[0].geometry);
      meshes.forEach((mesh, i) => {
        instances.getMatrixAt(i, at);
        assert.deepEqual(at.toArray(), mesh.matrixWorld.toArray());
        assert.ok(!leaves.moving.has(mesh));
        covered += 1;
      });
    }
    // Slab, ceiling and table on every floor; the walls on all but the hall.
    assert.equal(covered, 10 + 10 + 10 + 9);
  });

  it("does not mix kinds, panes or mirrored pieces", () => {
    const geometry = new THREE.BoxGeometry(1, 1, 1);
    const [solid, glass] = [new THREE.MeshBasicMaterial(), new THREE.MeshBasicMaterial({ transparent: true })];
    const entry = (material, kind, scale = 1) => {
      const object = new THREE.Mesh(geometry, material);
      object.scale.x = scale;
      object.updateMatrixWorld(true);
      return { object, kind };
    };
    const none = new Set();
    assert.equal(repeatedDraws([entry(solid, "wall"), entry(solid, "furniture")], none), 0);
    assert.equal(repeatedDraws([entry(glass, "opening"), entry(glass, "opening")], none), 0);
    assert.equal(repeatedDraws([entry(solid, "wall"), entry(solid, "wall", -1)], none), 0);
    assert.equal(repeatedDraws([entry(solid, "wall"), entry(solid, "wall"), entry(solid, "wall")], none), 2);
    assert.equal(INACTIVE_LAYER, 31);
  });
});

describe("closing the viewer", () => {
  it("releases a model with moving doors however often it is asked", () => {
    const { disposeScene } = lib("dispose");
    const scene = new THREE.Group();
    const batch = new THREE.BatchedMesh(1, 24, 36, new THREE.MeshBasicMaterial());
    batch.addInstance(batch.addGeometry(new THREE.BoxGeometry()));
    scene.add(batch);

    // What a second release did to the app: three.js itself does not allow it.
    disposeScene(scene);
    assert.throws(() => batch.dispose(), TypeError);
    assert.doesNotThrow(() => disposeScene(scene));
  });
});
