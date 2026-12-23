"""
ArchX3D — how long each stage may take
======================================
Every time limit in the pipeline, in one place, in seconds.

They used to be written where they were used, and disagreed: the wizard
allowed a build 60 minutes while the Blender step inside it was stopped at 15,
and the one-shot endpoint gave the whole pipeline the same 15 its largest step
had. The limit on a whole run is now computed from the limits of the steps in
it, so an outer limit can never cut off an inner one that is still within its
own.

These are backstops against a hung process, not targets: the largest recorded
model (260 rooms) spends under a minute in Blender.
"""

from __future__ import annotations

#: A step with no more specific limit below.
DEFAULT_STEP = 900

#: Blender building and exporting the model.
MODEL_STEP = 1800

#: Blender rendering the walkthrough's frames. By far the slowest stage on a
#: machine without a graphics card, and optional: when it runs out of time the
#: build keeps its finished model and goes without the video.
VIDEO_STEP = 2700

#: Joining the frames into a video. ``video_stitcher`` gives ffmpeg 600 s and
#: may then fall back to OpenCV.
STITCH_STEP = 900

#: Photograph analysis: several network calls per image, each with retries.
VISION_STEP = 1800

#: Reading and reconstructing the drawing, and checking the exported file.
#: These run inside main.py and have no limit of their own; this is only what
#: ``build_limit`` leaves room for.
OVERHEAD = 1200


def build_limit(video: bool) -> int:
    """The limit on one whole ``main.py`` build that does no AI analysis."""
    return OVERHEAD + MODEL_STEP + (VIDEO_STEP + STITCH_STEP if video else 0)
