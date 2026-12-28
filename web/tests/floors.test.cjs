/** Tests for listing the storeys of tall buildings (`lib/floors`). */

const assert = require("node:assert/strict");
const { describe, it } = require("node:test");

const { floorGroups, groupName, nextFloor, storeyNumber } = require("../.test-build/floors.js");
const { placePlan } = require("../.test-build/storeys.js");

const level = (n, name, repeats = null, building = "b1") => ({
  id: `${building}.l${n}`, name, building_id: building, building: building.toUpperCase(),
  index: n, elevation: 3 * n, repeats, rooms: [`${building}r${n}`],
});

describe("storeys that repeat a plan", () => {
  const names = ["First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh", "Eighth", "Ninth"];
  const tower = [
    level(0, "Ground floor"),
    ...names.map((n, i) => level(i + 1, `${n} floor`, i === 0 ? null : "b1.l1")),
    level(10, "Roof"),
  ];

  it("are one entry that says which floors it is for", () => {
    const groups = floorGroups(tower);
    assert.deepEqual(groups.map((g) => g.label), ["Ground floor", "Floors 1–9 (same plan)", "Roof"]);
    assert.equal(groups[1].levels.length, 9);
    assert.deepEqual(groups[1].rooms, ["b1r1"], "the rooms of the storey that was drawn");
  });

  it("are listed whatever order they arrive in, building by building", () => {
    const groups = floorGroups([...tower].reverse().concat(level(0, "Level 0", null, "b2")));
    assert.deepEqual(groups.map((g) => g.id), ["b1.l0", "b1.l1", "b1.l10", "b2.l0"]);
  });

  it("stand alone when the storey they copy is not there", () => {
    assert.deepEqual(floorGroups([level(3, "Third floor", "b1.l1")]).map((g) => g.label), ["Third floor"]);
    assert.deepEqual(floorGroups(undefined), []);
  });

  it("step within a building only", () => {
    const groups = floorGroups([...tower, level(0, "Level 0", null, "b2")]);
    assert.equal(nextFloor(groups, "b1.l0", 1).id, "b1.l1");
    assert.equal(nextFloor(groups, "b1.l10", 1), null);
    assert.equal(nextFloor(groups, "b1.l0", -1), null);
    assert.equal(nextFloor(groups, null, 1), null);
  });
});

describe("names of several storeys", () => {
  it("reads as ranges and lists", () => {
    assert.equal(groupName(["Second floor", "Fourth floor", "Sixth floor"]), "Floors 2, 4, 6");
    assert.equal(groupName(["First floor", "Second floor", "Third floor", "Level 15 floor"]), "Floors 1–3, 15");
    assert.equal(groupName(["Ground floor", "First floor"]), "Ground floor and First floor");
    assert.equal(groupName(["Mezzanine", "First floor", "Second floor"]), "Mezzanine to Second floor");
  });

  it("finds the number in the names the engine gives", () => {
    assert.deepEqual(
      ["First floor", "Twelfth floor", "Level 13 floor", "Level 4", "21st floor", "Ground floor", "Basement 2"]
        .map(storeyNumber),
      [1, 12, 13, 4, 21, null, null],
    );
  });
});

describe("placing a plan in a tall stack", () => {
  it("moves it straight to its floor", () => {
    assert.deepEqual(placePlan([["a", "b", "c", "d"], ["e"]], "a", 2), [["b", "c", "a", "d"], ["e"]]);
    assert.deepEqual(placePlan([["a", "b"]], "a", 5), [["a", "b"]]);
  });
});
