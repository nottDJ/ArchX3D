"""
ArchX3D — Video stitching
=========================
Assembles the frames Blender rendered into ``output/walkthrough.mp4``.

Two encoders, in order of preference:

1. **ffmpeg** (on ``PATH``, or named by ``ARCHX3D_FFMPEG``) — H.264 in
   ``yuv420p``, which every browser, WebView and phone plays.
2. **OpenCV** — the fallback when ffmpeg is not installed. Its ``mp4v`` codec
   (MPEG-4 Part 2) opens in desktop players such as VLC but does *not* play in
   browsers, so the log says which encoder was used.

The frame rate comes from ``config.json`` → ``render.fps``: the same number
Blender animated the camera for. It used to be hard-coded to 30 here while the
config said 24, so every walkthrough played 25 % fast.
"""

import json
import os
import re
import shutil
import subprocess
import sys

from app_paths import code_path, data_path

#: Windows ``CREATE_NO_WINDOW`` (0 elsewhere, where it means "no flags").
#: The desktop app runs the backend without a console, and Windows gives a
#: console program started from such a process a new, visible terminal of its
#: own. Output is captured through pipes, so there is nothing for it to show.
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# The frames to read and the video to write both live under the *data* root,
# not beside this file. Running from a checkout the two are the same directory,
# which is why deriving them from __file__ went unnoticed; inside a frozen
# build they are not. There the code is unpacked into PyInstaller's temp
# directory while the pipeline renders into %LOCALAPPDATA%\ArchX3D, so this
# looked for frames under the bundle, found none, and exited — and because
# step 4 is spawned as non-critical, the run still reported success while
# silently producing no walkthrough.mp4. See modules/app_paths.py.
OUTPUT_DIR = data_path('output')
FRAMES_DIR = os.path.join(OUTPUT_DIR, 'frames')
VIDEO_OUTPUT_PATH = os.path.join(OUTPUT_DIR, 'walkthrough.mp4')

DEFAULT_FPS = 24
_FRAME_NAME = re.compile(r"^frame_(\d+)\.png$", re.IGNORECASE)


def configured_fps(config_path=None):
    """``render.fps`` from config.json, or the default when absent or absurd."""
    path = config_path or code_path('config.json')
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            fps = json.load(fh).get('render', {}).get('fps', DEFAULT_FPS)
        fps = float(fps)
    except (OSError, ValueError, TypeError, AttributeError):
        return DEFAULT_FPS
    if not (1 <= fps <= 120):
        return DEFAULT_FPS
    return int(fps) if fps == int(fps) else fps


def list_frames(frames_dir):
    """Rendered frames in order. Anything not named ``frame_NNNN.png`` is ignored."""
    numbered = []
    for name in os.listdir(frames_dir):
        match = _FRAME_NAME.match(name)
        if match:
            numbered.append((int(match.group(1)), name))
    return [name for _, name in sorted(numbered)]


def find_ffmpeg():
    """The ffmpeg to use, or ``None``."""
    explicit = os.environ.get("ARCHX3D_FFMPEG")
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    return shutil.which("ffmpeg")


def encode_with_ffmpeg(ffmpeg, frames_dir, files, fps, output_path):
    """H.264 via ffmpeg. Returns True on success."""
    # A concat list rather than a `frame_%04d.png` pattern: it does not care
    # whether the numbering starts at 1 or has gaps.
    list_path = os.path.join(frames_dir, "frames.txt")
    with open(list_path, "w", encoding="utf-8") as fh:
        for name in files:
            fh.write("file '%s'\n" % name.replace("'", "'\\''"))
            fh.write("duration %.6f\n" % (1.0 / fps))
    command = [
        ffmpeg, "-y", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", list_path,
        "-r", str(fps),
        # yuv420p needs even dimensions; pad by a pixel if the render is odd.
        "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
        "-movflags", "+faststart",
        output_path,
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=600,
                                creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"WARNING: ffmpeg could not be run ({exc})")
        return False
    finally:
        try:
            os.remove(list_path)
        except OSError:
            pass
    if result.returncode != 0 or not _non_empty(output_path):
        tail = " | ".join((result.stderr or "").strip().splitlines()[-3:])
        print(f"WARNING: ffmpeg failed ({tail or 'no output'})")
        return False
    return True


def encode_with_opencv(frames_dir, files, fps, output_path):
    """MPEG-4 via OpenCV. Returns True on success."""
    try:
        import cv2
    except ImportError as exc:
        print(f"ERROR: OpenCV is not available ({exc})")
        return False

    first = cv2.imread(os.path.join(frames_dir, files[0]))
    if first is None:
        print(f"ERROR: Could not read the first frame: {files[0]}")
        return False
    height, width = first.shape[:2]

    video = cv2.VideoWriter(output_path, cv2.VideoWriter_fourcc(*'mp4v'),
                            float(fps), (width, height))
    if not video.isOpened():
        print("ERROR: OpenCV could not open the video writer")
        return False
    written = 0
    try:
        for i, filename in enumerate(files):
            frame = cv2.imread(os.path.join(frames_dir, filename))
            if frame is None or frame.shape[:2] != (height, width):
                print(f"WARNING: Skipping unreadable frame: {filename}")
                continue
            video.write(frame)
            written += 1
            if (i + 1) % 20 == 0:
                print(f"Processed {i + 1}/{len(files)} frames...")
    finally:
        video.release()
    return written > 0 and _non_empty(output_path)


def _non_empty(path):
    return os.path.isfile(path) and os.path.getsize(path) > 0


def stitch_video(frames_dir=None, output_path=None, fps=None):
    print("--- Step 4: Video Stitching ---")
    frames_dir = frames_dir or FRAMES_DIR
    output_path = output_path or VIDEO_OUTPUT_PATH
    fps = fps or configured_fps()

    if not os.path.isdir(frames_dir):
        print(f"ERROR: Frames directory not found at {frames_dir}")
        sys.exit(1)

    files = list_frames(frames_dir)
    if not files:
        print(f"ERROR: No PNG frames found in {frames_dir}")
        sys.exit(1)

    print(f"Found {len(files)} frames at {fps} fps "
          f"({len(files) / float(fps):.1f} s). Starting compilation...")

    ok = False
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        ok = encode_with_ffmpeg(ffmpeg, frames_dir, files, fps, output_path)
        if ok:
            print("Encoder: ffmpeg (H.264, plays in browsers)")
    if not ok:
        ok = encode_with_opencv(frames_dir, files, fps, output_path)
        if ok:
            print("Encoder: OpenCV (MPEG-4; install ffmpeg for a video that "
                  "also plays in browsers)")

    if not ok:
        # The frames are kept: they took minutes to render and can be
        # stitched by hand.
        print(f"CRITICAL ERROR: no video was written. The frames are kept in {frames_dir}")
        sys.exit(1)

    print(f"SUCCESS: Video saved to {output_path}")
    print(f"Cleaning up: Removing frames directory {frames_dir}")
    shutil.rmtree(frames_dir, ignore_errors=True)


if __name__ == "__main__":
    stitch_video()
