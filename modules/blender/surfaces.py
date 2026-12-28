"""
ArchX3D — Patterns the viewer can see
=====================================
Floorboards, tiles and paving as small images, for the surfaces that would
otherwise reach the viewer as one flat colour.

Why images, when the materials are procedural
---------------------------------------------
A procedural floor is right in Blender and has no meaning in glTF, which carries
a factor or an image and nothing else; :func:`blender.materials.flattened_for_export`
replaces every graph with its flat colour on the way out. On a chair leg nobody
notices. A floor is a third of what is in view, and flat it gives no sense of
size at all: nothing in the room says whether it is three metres long or ten.

So the few surfaces that cover whole rooms carry a picture of themselves, made
here from the colour they already have. It is drawn, not photographed: a board
is a tone, a grain and a joint, a tile is a tone and a line of grout. Drawn that
way each is a few kilobytes and repeats without a seam, and there is no texture
library to ship, licence or lose.

An image is laid at its true size. ``span`` is the metres it covers, and the
meshes that use it are given texture coordinates to match, so a 600 mm tile is
600 mm in every room of every building.

Nothing here is random: the same colour always makes the same image, byte for
byte, because a build that differs from the last one with nothing changed is a
build nobody can check.
"""

from __future__ import annotations

from typing import Dict, NamedTuple, Optional, Tuple

import bpy

from . import colour


class Pattern(NamedTuple):
    """What a repeating surface looks like, and how much floor one image covers."""

    kind: str               # "boards" or "tiles"
    span: Tuple[float, float]   # metres, along u and v
    across: int             # boards or tiles along v
    along: int              # tiles along u; ignored for boards
    joint: float            # metres
    contrast: float         # how much one board or tile differs from the next


PATTERNS: Dict[str, Pattern] = {
    "boards": Pattern("boards", (2.4, 1.2), 8, 1, 0.003, 0.10),
    "floor_tiles": Pattern("tiles", (1.2, 1.2), 2, 2, 0.004, 0.02),
    "small_tiles": Pattern("tiles", (1.2, 1.2), 4, 4, 0.004, 0.03),
    "wall_tiles": Pattern("tiles", (1.2, 1.2), 4, 2, 0.003, 0.02),
    "paving": Pattern("tiles", (1.8, 1.8), 3, 3, 0.008, 0.07),
}

#: Pixels along each side of an image. Three millimetres a pixel at most, which
#: is finer than a joint and coarser than a screen shows from standing height.
SIZE = 384

#: The properties a patterned material carries.
IMAGE = "archx3d_image"
SPAN_U, SPAN_V = "archx3d_span_u", "archx3d_span_v"


def _tones(count: int, seed: int):
    """Repeatable numbers from -1 to 1, one for each board or tile."""
    import numpy as np
    k = np.arange(count, dtype=np.uint64)
    mixed = (k * np.uint64(2654435761) + np.uint64(seed) * np.uint64(40503)) % np.uint64(2 ** 32)
    mixed = (mixed ^ (mixed >> np.uint64(15))) * np.uint64(2246822519) % np.uint64(2 ** 32)
    return (mixed % np.uint64(10007)).astype(float) / 5003.0 - 1.0


def shade(pattern: Pattern, size: int = SIZE):
    """How light every pixel of a pattern is, as a factor on its colour.

    ``(size, size)`` with rows going up. Averages one, so a floor keeps the
    colour it was given.
    """
    import numpy as np
    rows = (np.arange(size) + 0.5) / size
    v = rows * pattern.across
    lane = np.floor(v).astype(int)
    joint_v = max(1.0, pattern.joint / pattern.span[1] * size)
    from_v = np.minimum(v - lane, 1 - (v - lane)) * size / pattern.across
    out = np.ones((size, size))
    if pattern.kind == "boards":
        columns = (np.arange(size) + 0.5) / size
        # Each board starts somewhere else along the floor, and is its own piece
        # of wood: a tone for the board and a grain that runs its whole length.
        starts = (_tones(pattern.across, 7) + 1.0) / 2.0
        tone = _tones(pattern.across * 2, 3)
        grain = _tones(size, 11)
        grain = (grain + np.roll(grain, 1) + 0.5 * np.roll(grain, 2)) / 2.5
        joint_u = max(1.0, pattern.joint / pattern.span[0] * size)
        for r in range(size):
            u = (columns + starts[lane[r]]) % 1.0 * 2.0
            piece = np.floor(u).astype(int)
            out[r] = 1.0 + pattern.contrast * tone[lane[r] * 2 + piece] + 0.045 * grain[r]
            ends = np.minimum(u - piece, 1 - (u - piece)) * size / 2.0
            out[r][ends < joint_u / 2.0] *= 0.62
        out[from_v < joint_v / 2.0] *= 0.62
    else:
        u = (np.arange(size) + 0.5) / size * pattern.along
        column = np.floor(u).astype(int)
        tone = _tones(pattern.across * pattern.along, 5)
        out = 1.0 + pattern.contrast * tone[lane[:, None] * pattern.along + column[None, :]]
        from_u = np.minimum(u - column, 1 - (u - column)) * size / pattern.along
        joint_u = max(1.0, pattern.joint / pattern.span[0] * size)
        grout = (from_v[:, None] < joint_v / 2.0) | (from_u[None, :] < joint_u / 2.0)
        out = np.where(grout, 0.80, out)
    return out / out.mean()


def _image(name: str, color_hex: str, pattern: Pattern) -> "bpy.types.Image":
    import numpy as np
    found = bpy.data.images.get(name)
    if found is not None:
        return found
    base = np.array(colour.to_unit(color_hex)[:3])
    # Rounded to whole steps so that long runs of a tone are one tone, which is
    # what makes the file small.
    levels = np.clip(np.round(shade(pattern)[:, :, None] * base * 255.0), 0, 255) / 255.0
    pixels = np.ones((SIZE, SIZE, 4), dtype=np.float32)
    pixels[:, :, :3] = levels
    image = bpy.data.images.new(name, SIZE, SIZE, alpha=False)
    image.pixels.foreach_set(pixels.ravel())
    image.update()
    image.pack()
    return image


def patterned(material: "bpy.types.Material", color_hex: str, pattern_name: str
              ) -> "bpy.types.Material":
    """A material of its own that is seen as boards or tiles in the viewer.

    A copy, because the original may be on furniture too, which has no texture
    coordinates and would take the colour of one corner pixel.
    """
    pattern = PATTERNS[pattern_name]
    name = "%s_%s" % (material.name, pattern_name)
    found = bpy.data.materials.get(name)
    if found is not None:
        return found
    copy = material.copy()
    copy.name = name
    hexed = colour.to_hex(colour.to_unit(color_hex))
    copy[IMAGE] = _image("%s_%s" % (pattern_name, hexed.lstrip("#").lower()), hexed, pattern).name
    copy[SPAN_U], copy[SPAN_V] = pattern.span
    copy["archx3d_base_color"] = hexed
    return copy


def span_of(material: Optional["bpy.types.Material"]) -> Optional[Tuple[float, float]]:
    """The metres one image of a material covers, or ``None`` when it has none."""
    if material is None or IMAGE not in material:
        return None
    return float(material[SPAN_U]), float(material[SPAN_V])
