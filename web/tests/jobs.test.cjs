/**
 * Jobs and resuming: what the wizard shows for a job, and where a stored
 * project reopens.
 *
 * Before: a running job was an indeterminate bar; a failed analysis was not
 * drawn at all; a cancelled job was an unknown status the stream discarded;
 * and a project left unfinished could be listed but never reopened, because
 * the wizard only started fresh. These pin the pure rules behind the fixes.
 */

const assert = require("node:assert/strict");
const { describe, it } = require("node:test");

const {
  isJobFinished,
  jobProgress,
  jobStages,
  resumeStep,
} = require("../.test-build/viewer/lib/wizard.js");
const {
  isJobStatus,
  isTerminalStatus,
  parseJobEvent,
} = require("../.test-build/viewer/lib/generation.js");
const { defaultName } = require("../.test-build/viewer/lib/projectIndex.js");

function job(kind, status, events = []) {
  return { kind, status, events: events.map((s) => ({ status: s, message: "", at: 0 })) };
}

describe("job stages", () => {
  it("marks what is done, what is running and what is left", () => {
    const stages = jobStages(job("generate", "BUILDING_SCENE"));
    assert.deepEqual(
      stages.map((s) => s.state),
      ["done", "done", "active", "todo", "todo"],
    );
    assert.equal(stages[2].label, "Building in Blender");
  });

  it("is all done when the job finished well", () => {
    for (const [kind, last] of [["generate", "COMPLETED"], ["analyse", "READY_FOR_REVIEW"]]) {
      const stages = jobStages(job(kind, last));
      assert.ok(stages.every((s) => s.state === "done"), kind);
      assert.equal(jobProgress(job(kind, last)), 1);
    }
  });

  it("keeps the stage a failed job stopped in, from its event log", () => {
    const failed = job("generate", "FAILED", ["QUEUED", "GENERATING_GEOMETRY", "BUILDING_SCENE", "FAILED"]);
    const stages = jobStages(failed);
    assert.equal(stages.find((s) => s.state === "active").status, "BUILDING_SCENE");
    assert.equal(stages.filter((s) => s.state === "done").length, 2);
  });

  it("does the same for a cancelled analysis", () => {
    const cancelled = job("analyse", "CANCELLED", ["QUEUED", "EXTRACTING_DXF", "CANCELLED"]);
    assert.equal(jobStages(cancelled).find((s) => s.state === "active").status, "EXTRACTING_DXF");
  });

  it("progress only ever moves forward through the stages", () => {
    const order = ["QUEUED", "GENERATING_GEOMETRY", "BUILDING_SCENE", "EXPORTING_GLB", "COMPLETED"];
    let previous = -1;
    for (const status of order) {
      const value = jobProgress(job("generate", status));
      assert.ok(value > previous && value <= 1, `${status}: ${value}`);
      previous = value;
    }
  });

  it("tolerates a job with no events and an unknown kind", () => {
    assert.equal(jobStages(job("generate", "FAILED")).filter((s) => s.state === "done").length, 0);
    assert.ok(jobStages({ kind: "mystery", status: "QUEUED", events: [] }).length > 0);
  });
});

describe("terminal statuses", () => {
  it("a cancelled job is finished, everywhere", () => {
    assert.equal(isJobFinished("CANCELLED"), true);
    assert.equal(isTerminalStatus("CANCELLED"), true);
    assert.equal(isJobStatus("CANCELLED"), true);
    for (const status of ["COMPLETED", "FAILED", "READY_FOR_REVIEW"]) {
      assert.equal(isJobFinished(status), true, status);
    }
    for (const status of ["QUEUED", "BUILDING_SCENE", "ANALYSING"]) {
      assert.equal(isJobFinished(status), false, status);
    }
  });

  it("the stream accepts a cancelled event rather than discarding it", () => {
    assert.deepEqual(parseJobEvent('{"status":"CANCELLED","message":"Cancelled."}'), {
      status: "CANCELLED",
      message: "Cancelled.",
    });
    assert.equal(parseJobEvent('{"status":"NONSENSE"}'), null);
    assert.equal(parseJobEvent("not json"), null);
  });
});

describe("resuming a stored project", () => {
  const dxf = { filename: "plan.dxf", bytes: 10 };

  it("a running job wins over the saved stage", () => {
    assert.equal(resumeStep({ stage: "generated", dxf, active_job: { kind: "generate" } }), "generate");
    assert.equal(resumeStep({ stage: "dxf_uploaded", dxf, active_job: { kind: "analyse" } }), "images");
  });

  it("an analysed project reopens at the review", () => {
    assert.equal(resumeStep({ stage: "analysed", dxf, active_job: null }), "review");
  });

  it("a built project reopens at its result, unless its model is gone", () => {
    assert.equal(resumeStep({ stage: "generated", dxf, has_model: true }), "walkthrough");
    assert.equal(resumeStep({ stage: "generated", dxf, has_model: false }), "review");
  });

  it("a project with only a drawing reopens at the images step", () => {
    assert.equal(resumeStep({ stage: "dxf_uploaded", dxf }), "images");
    assert.equal(resumeStep({ stage: "images_uploaded", dxf }), "images");
  });

  it("a project with nothing starts at the beginning", () => {
    assert.equal(resumeStep({ stage: "created", dxf: null }), "plan");
  });

  it("goes back to the drawings while a floor is in doubt, and to analysis once they changed", () => {
    const several = { dxf, drawings: [{}, {}] };
    assert.equal(resumeStep({ ...several, stage: "dxf_uploaded", drawings_ready: false }), "plan");
    assert.equal(resumeStep({ ...several, stage: "dxf_uploaded", drawings_ready: true }), "images");
    assert.equal(resumeStep({ ...several, stage: "analysed", drawings_changed: true }), "images");
    assert.equal(resumeStep({ ...several, stage: "generated", drawings_changed: false }), "walkthrough");
  });
});

describe("project names", () => {
  it("the name stored with the project is used as it is", () => {
    const manifest = { project_id: "a", dxf: { filename: "floor_plan-v2.dxf" }, name: "  Lakeside house " };
    assert.equal(defaultName(manifest), "Lakeside house");
  });

  it("falls back to the drawing's file name, then to a placeholder", () => {
    assert.equal(defaultName({ project_id: "a", dxf: { filename: "floor_plan-v2.dxf" } }), "floor plan v2");
    assert.equal(defaultName({ project_id: "a", dxf: { filename: "x.dxf" }, name: "   " }), "x");
    assert.equal(defaultName({ project_id: "a", dxf: null, name: 7 }), "Untitled project");
  });
});

describe("requests to the engine", () => {
  const { engineFetch } = require("../.test-build/viewer/lib/engineFetch.js");
  const QUICK = [1, 1, 1];
  const original = globalThis.fetch;
  /** Refuse the first `refusals` connections, then answer. */
  const flaky = (refusals) => {
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push(`${init?.method ?? "GET"} ${new URL(url).pathname}`);
      if (calls.length <= refusals) throw new TypeError("Failed to fetch");
      return { ok: true, status: 200 };
    };
    return calls;
  };
  const restore = () => { globalThis.fetch = original; };

  it("repeats a read that was refused", async () => {
    const calls = flaky(2);
    try {
      assert.equal((await engineFetch("http://127.0.0.1:1/api/projects", undefined, QUICK)).status, 200);
      assert.equal(calls.length, 3);
    } finally { restore(); }
  });

  it("sends a write once, after making sure the engine answers", async () => {
    const calls = flaky(2);
    try {
      await engineFetch("http://127.0.0.1:1/api/projects", { method: "POST" }, QUICK);
      assert.deepEqual(calls.slice(-2), ["GET /api/health", "POST /api/projects"]);
      assert.equal(calls.filter((call) => call.startsWith("POST")).length, 1);
    } finally { restore(); }
  });

  it("gives up on an engine that is really gone, and never repeats a write", async () => {
    const calls = flaky(Infinity);
    try {
      await assert.rejects(engineFetch("http://127.0.0.1:1/api/x", undefined, QUICK));
      assert.equal(calls.length, 4);
      await assert.rejects(engineFetch("http://127.0.0.1:1/api/x", { method: "DELETE" }, QUICK));
      assert.equal(calls.filter((call) => call.startsWith("DELETE")).length, 1);
    } finally { restore(); }
  });
});
