"""
ArchX3D — files that are always whole
=====================================
A project's scene graph, review and manifest are the user's work. Opening one
of them for writing truncates it first, so an app closed (or a laptop that ran
out of battery) in that instant left an empty file where an afternoon's review
had been. Everything here writes beside the real file and moves the finished
copy over it: a reader sees the old file or the new one, never half of either.

Stdlib only: ``vision.schema`` uses this inside Blender's own interpreter.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any


def replace(source: str, destination: str, attempts: int = 20) -> None:
    """``os.replace`` that waits out a reader holding the destination open.

    On Windows a file being read — the viewer downloading ``model.glb``, an
    antivirus scanning a manifest — cannot be replaced until the reader lets
    go, which is normally a matter of milliseconds.
    """
    for attempt in range(attempts):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.1 * (attempt + 1))


def write_json(path: str, payload: Any, indent: int = 2) -> None:
    """Write ``payload`` to ``path`` so the file is never seen half-written."""
    temporary = "%s.%s.tmp" % (path, uuid.uuid4().hex[:8])
    try:
        with open(temporary, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=indent)
            fh.flush()
            os.fsync(fh.fileno())
        replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass
