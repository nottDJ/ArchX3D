# Progress towards the 2.1 client release

The working record of this effort: what is done, what the evidence is, what is
next. Branch `develop/2.1-client-ready`, from `checkpoint/2.1.0` (`dcc978c`),
which is never modified. Nothing is pushed.

## Milestones

| Milestone | State | Evidence |
|---|---|---|
| M0 Baseline | Done | 1,775 Python, 212 web and 9 real-Blender tests on the checkpoint |
| M1 No lost work | Done | `tests/test_no_lost_work.py`; real builds, including one stopped by the time limit |
| M2 No dead ends | Done | 35 interface findings worked through; two browser journeys with failures injected |
| M3 Geometry | Done | Door recall 0.900 → 0.943, window recall 0.880 → 0.923, precision up; `tests/test_recon_recall.py` |
| M4 3D quality | Done | 29 plans audited; rooms inspected by eye; viewer 18 → 45 fps on integrated graphics |
| M5 Desktop release | Waiting for a person | Installer rebuilt; packaged app passes the journey; **this build not yet installed** (an earlier 2.1.0 build passed every install check on 2026-11-15) |

Current results and limitations are in `RELEASE_STATUS.md`.

## Worth knowing

- **The release shell can run an old backend.** `target/release/backend` is
  only copied when Cargo reruns its build script; in December it was still
  November's, so checks "of the packaged app" were checking the wrong code.
  `build.ps1` now refreshes it. The installer itself was always packed from
  `desktop/dist`.
- Look at pictures, not only at checks: the stale backend, furniture on the
  floor and lamps washing rooms out all passed every automated check.
- This computer has ports 61836-63811 reserved, probably by Cloudflare WARP or
  Hyper-V networking. Error 10013 from anything local is that, not a bug in the
  code that reports it. The app and the tests step over it
  (`modules/local_ports.py`).
- Testing the shell without touching the installed app's data needs both `LOCALAPPDATA` and
  `WEBVIEW2_USER_DATA_FOLDER` (see `docs/RELEASING.md` §4).

- The viewer remembers Walk or Orbit. Give each automated run its own
  `WEBVIEW2_USER_DATA_FOLDER`, or it inherits what the last one clicked.
- Only `modules/vision/vlm.py` and `modules/style_generator.py` can contact an
  AI service, and both need consent passed to them. `tests/test_ai_consent.py`
  fails if a third appears.

## Left for later

- Compare: the two viewers share their settings.
- Per-frame Blender "Saved:" lines clutter the build log of a video.
- Doors and windows cannot be added or corrected in the review step.
- Image textures in the GLB.

## Needs a person

- `desktop/verify-install.ps1` run as administrator on this build, and a clean
  Windows PC.
- Real client-style DXF drawings, and a real DWG with a converter installed.
