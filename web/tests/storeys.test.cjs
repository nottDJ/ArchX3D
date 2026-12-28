/** Tests for putting a sheet's plans in order by hand (`lib/storeys`). */

const assert = require("node:assert/strict");
const { describe, it } = require("node:test");

const { assignPlan, movePlan, sameStacks } = require("../.test-build/storeys.js");

describe("floor order", () => {
  it("moves a plan up and down within its building only", () => {
    const stacks = [["s1", "s2", "s3"], ["s4"]];
    assert.deepEqual(movePlan(stacks, "s1", 1), [["s2", "s1", "s3"], ["s4"]]);
    assert.deepEqual(movePlan(stacks, "s3", -1), [["s1", "s3", "s2"], ["s4"]]);
    assert.deepEqual(stacks, [["s1", "s2", "s3"], ["s4"]], "the input is untouched");
  });

  it("leaves the top and bottom floors where they are at the ends", () => {
    const stacks = [["s1", "s2"]];
    assert.deepEqual(movePlan(stacks, "s2", 1), stacks);
    assert.deepEqual(movePlan(stacks, "s1", -1), stacks);
  });

  it("puts a plan on top of another building, dropping an emptied one", () => {
    assert.deepEqual(assignPlan([["s1"], ["s2"]], "s2", 0), [["s1", "s2"]]);
    assert.deepEqual(assignPlan([["s1"], ["s2"]], "s1", 1), [["s2", "s1"]]);
  });

  it("gives a plan a building of its own", () => {
    assert.deepEqual(assignPlan([["s1", "s2"]], "s1", -1), [["s2"], ["s1"]]);
  });

  it("changes nothing when a plan is already in the building chosen", () => {
    const stacks = [["s1", "s2"]];
    assert.equal(assignPlan(stacks, "s1", 0), stacks);
  });

  it("compares by floor order, not by which building is listed first", () => {
    assert.ok(sameStacks([["s1"], ["s2", "s3"]], [["s2", "s3"], ["s1"]]));
    assert.ok(!sameStacks([["s2", "s3"]], [["s3", "s2"]]));
    assert.ok(!sameStacks([["s1", "s2"]], [["s1"], ["s2"]]));
  });
});
