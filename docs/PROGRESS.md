# Progress towards the 2.1 client release

The working record of this effort: what is done, what the evidence is, what is
next. Branch `develop/2.1-client-ready`, from `checkpoint/2.1.0` (`dcc978c`),
which is never modified. Nothing is pushed.

## Milestones

| Milestone | State | Evidence |
|---|---|---|
| M0 Baseline | Done | 1,775 Python, 212 web and 9 real-Blender tests pass on the checkpoint; type check clean |
| M1 No lost work | Done | `tests/test_no_lost_work.py` (18 of its 20 tests failed before the fix); real builds with a finished video and with one stopped by the time limit |
| M2 No dead ends | In progress | Interface audit complete: 35 findings, listed below |
| M3 Geometry | In progress | Separate worktree, branch `work/geometry-recall` |
| M4 3D quality | Not started | |
| M5 Desktop release | Not started | The existing 16 November installer predates all of this |

## M2 findings still open

Blocker: unreadable "Generate 3D model" button.
High: failed Apply erases edits; furniture material and colour edits look
ignored; pasted objects and added lights invisible until Apply; result page
cannot be reopened; drag and drop in the installed app (to be checked); review
plan unreadable in the light theme; hidden projects cannot be shown again;
"New" does nothing inside the wizard; edits can carry into another project;
false "will be empty" label; polling stops after one error.
Medium and low findings are tracked as they are taken up.

## Seen, for M4

- Wood grain on floors and wardrobes is blotchy and far too large.

## Deferred by the owner

- Command-line builds can send sample photographs or drawing data to Gemini
  when an API key is set. Until that is fixed, build client drawings from the
  command line with `--offline`. The wizard and the installed app ask first.

## Needs a person

- `desktop/verify-install.ps1` run as administrator, and a clean Windows PC.
- Real client-style DXF drawings, and a real DWG with a converter installed.
