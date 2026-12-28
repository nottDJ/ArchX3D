/** Tests for a building issued as one drawing per floor (`lib/drawings`). */

const assert = require("node:assert/strict");
const { describe, it } = require("node:test");

const {
  ROOF, STOREYS, chooseFloors, choices, floorsText, moveDrawing, movableStack, repeatChoices,
  sourceText, storeyName, withInclude, without,
} = require("../.test-build/drawings.js");

const drawing = (filename, keys, more = {}) => ({
  filename, name: filename, bytes: 1, unit: "metres", size: [12, 9], rooms: 5, kind: "plan",
  status: "used", reason: null, floors: keys.map((key) => ({ key, name: storeyName(key) })),
  source: "title", notes: [], movable: true, chosen: false, include: null, ...more,
});
const floorsOf = (rows) => Object.fromEntries(rows.map((r) => [r.filename, r.floors]));

describe("storey names", () => {
  it("names every storey the way the server does", () => {
    assert.deepEqual(
      [-2, -1, -0.5, 0, 0.5, 1, 12, 13, ROOF].map(storeyName),
      ["Basement 2", "Basement", "Lower ground floor", "Ground floor", "Mezzanine",
        "First floor", "Twelfth floor", "Level 13 floor", "Roof"],
    );
    assert.equal(new Set(STOREYS.map((s) => s.name)).size, STOREYS.length);
    assert.equal(STOREYS[0].name, "Roof", "listed the way a building stands");
  });

  it("describes a plan that stands for several storeys", () => {
    assert.equal(floorsText(drawing("a", [1, 2, 3, 4, 5, 6, 7, 8, 9]).floors), "First to ninth floor");
    assert.equal(floorsText(drawing("a", [2, 4]).floors), "Second floor, Fourth floor");
    assert.equal(floorsText([]), "Floor not settled");
  });

  it("says how a floor is known, and nothing when it is not", () => {
    assert.equal(sourceText(drawing("a", [1], { source: "file name" })), "from the file name");
    assert.equal(sourceText(drawing("a", [], { source: null })), null);
  });
});

describe("moving drawings", () => {
  const set = [drawing("g", [0]), drawing("f", [1]), drawing("r", [ROOF])];

  it("exchanges the floors of two neighbours and leaves the rest alone", () => {
    assert.deepEqual(floorsOf(moveDrawing(set, "g", 1)), { g: [1], f: [0], r: null });
    assert.deepEqual(floorsOf(moveDrawing(set, "r", -1)), { g: null, f: [ROOF], r: [1] });
    assert.deepEqual(choices(set).map((c) => c.floors), [null, null, null], "the input is untouched");
  });

  it("does nothing past the top or bottom", () => {
    assert.deepEqual(moveDrawing(set, "g", -1), choices(set));
    assert.deepEqual(moveDrawing(set, "r", 1), choices(set));
  });

  it("deals the floors out again around a plan for several storeys", () => {
    const tall = [drawing("g", [0]), drawing("t", [1, 2, 3])];
    assert.deepEqual(floorsOf(moveDrawing(tall, "t", -1)), { g: [3], t: [0, 1, 2] });
  });

  it("offers no move for a file that names its own floors, or is left out", () => {
    const rows = [...set, drawing("two", [2, 3], { movable: false }),
      drawing("e", [], { status: "left out", movable: false })];
    assert.deepEqual(movableStack(rows).map((d) => d.filename), ["g", "f", "r"]);
  });
});

describe("choosing a floor", () => {
  it("trades places with the drawing that had it", () => {
    const set = [drawing("a", [0]), drawing("b", [1])];
    assert.deepEqual(floorsOf(chooseFloors(set, "a", [1])), { a: [1], b: [0] });
  });

  it("takes nothing from a drawing it does not meet", () => {
    const set = [drawing("a", [0]), drawing("b", [1])];
    assert.deepEqual(floorsOf(chooseFloors(set, "a", [2])), { a: [2], b: null });
  });

  it("settles a clash without passing it on", () => {
    const set = [drawing("a", [1], { status: "problem" }), drawing("b", [1], { status: "problem" })];
    assert.deepEqual(floorsOf(chooseFloors(set, "b", [2])), { a: null, b: [2] });
  });

  it("keeps earlier choices when another thing changes", () => {
    const set = [drawing("a", [0], { chosen: true }), drawing("b", [1])];
    assert.deepEqual(withInclude(set, "b", false), [
      { filename: "a", floors: [0], include: null },
      { filename: "b", floors: null, include: false }]);
    assert.deepEqual(without(set, "a"), [{ filename: "b", floors: null, include: null }]);
  });

  it("repeats a plan upwards from an upper floor only", () => {
    assert.equal(repeatChoices(0).length, 0);
    assert.equal(repeatChoices(ROOF).length, 0);
    assert.deepEqual(repeatChoices(1).slice(0, 2).map((f) => f.key), [2, 3]);
    assert.equal(repeatChoices(59).length, 1);
  });
});
