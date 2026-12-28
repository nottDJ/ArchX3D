"""Sheets of floor plans for the storey tests: plates, cores, titles, marks.

Every plan is known exactly - outside walls, a lift shaft and a dog-leg stair
standing in one place on the building - and is drawn somewhere else on the
sheet, so where each storey has to end up is known too.
"""

from __future__ import annotations

import ezdxf
from shapely import affinity
from shapely.geometry import box
from shapely.ops import unary_union

T, P = 0.23, 0.115            # outside wall and partition


def plate(w=12.0, h=9.0, *, x=0.0, y=0.0, core=None, cross=None, stair=True, doors=True):
    """Walls of a ``w`` x ``h`` plate with its corner at ``(x, y)``.

    ``core`` is the corner of a 2 x 2 m lift shaft and the 2.8 m stairwell
    beside it, on the building's own axes. ``cross`` says where partitions stand.
    """
    walls = box(x, y, x + w, y + h).difference(box(x + T, y + T, x + w - T, y + h - T))
    cross = (x + w / 2.0 + 0.4,) if cross is None else cross
    for at in cross:
        walls = unary_union([walls, box(at, y + T, at + P, y + h - T)])
        if doors:
            walls = walls.difference(box(at - 0.1, y + 1.0, at + P + 0.1, y + 1.9))
    if doors:
        walls = walls.difference(box(x + 1.0, y - 0.1, x + 1.9, y + T + 0.1))
    if core:
        cx, cy = core
        shaft = box(cx, cy, cx + 2.0, cy + 2.0).difference(
            box(cx + 0.2, cy + 0.2, cx + 1.8, cy + 1.8)).difference(
            box(cx + 0.5, cy - 0.1, cx + 1.5, cy + 0.3))
        walls = walls.union(shaft)
        if stair:
            well = box(cx + 1.8, cy, cx + 5.0, cy + 5.2).difference(
                box(cx + 2.0, cy + 0.2, cx + 4.8, cy + 5.0)).difference(
                box(cx + 2.2, cy - 0.1, cx + 3.1, cy + 0.3))
            walls = walls.union(well)
    return walls


def risers(core, count=10, going=0.28):
    """A dog-leg in the stairwell of :func:`plate`: two flights of ``count``."""
    cx, cy = core
    top = cy + 5.0 - 1.2
    return [((x, top - i * going), (x + 1.3, top - i * going))
            for x in (cx + 2.02, cx + 3.48) for i in range(count)]


def sheet(path, plans, *, texts=(), text_height=0.35):
    """Draw ``plans`` and save. Each is ``dict(walls, at, title, stairs, notes)``.

    ``at`` is how far the plan is moved from the building's own axes. ``title``
    is a line or several, written under it. ``texts`` are ``(text, (x, y))``.
    """
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 6
    msp = doc.modelspace()

    def write(text, x, y, height=text_height):
        msp.add_text(text, height=height, dxfattribs={"layer": "A-TEXT", "insert": (x, y)})
    for p in plans:
        dx, dy = p.get("at", (0.0, 0.0))
        walls = affinity.translate(p["walls"], dx, dy)
        for part in getattr(walls, "geoms", [walls]):
            for ring in [part.exterior, *part.interiors]:
                msp.add_lwpolyline(list(ring.coords)[:-1], close=True,
                                   dxfattribs={"layer": "A-WALL"})
        for a, b in p.get("stairs", ()):
            msp.add_line((a[0] + dx, a[1] + dy), (b[0] + dx, b[1] + dy),
                         dxfattribs={"layer": "A-STAIR"})
        x0, y0, _x1, _y1 = walls.bounds
        titles = p.get("title") or ()
        for n, line in enumerate([titles] if isinstance(titles, str) else titles):
            write(line, x0 + 1.0, y0 - 1.6 - n * 1.6 * text_height)
        for text, (nx, ny) in p.get("notes", ()):
            write(text, nx + dx, ny + dy, 0.15)
    for text, (x, y) in texts:
        write(text, x, y)
    doc.saveas(path)
    return str(path)


def row(titles, *, step=20.0, y=0.0, x=0.0, **kw):
    """The same plate once per title, side by side."""
    return [dict(walls=plate(**kw), at=(x + n * step, y), title=t)
            for n, t in enumerate(titles)]
