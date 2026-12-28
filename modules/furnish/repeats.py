"""
ArchX3D — Storeys that repeat a plan
====================================
``TYPICAL FLOOR PLAN (1ST TO 9TH FLOOR)`` is one plan and nine storeys. The
plan is analysed and furnished as the first of them, and the other eight are
given copies of the result here.

Copying is not only quicker than furnishing nine times. The storeys are one
drawing, so what is found on it, by a photograph or by convention, holds for
all of them; and the 3D stage can share one mesh between pieces it knows to be
the same. What a copy may not do is block something its own storey has and the
plan's first storey has not: the stairs through every one of the storeys are
kept clear while the plan is furnished (see :mod:`modules.recon.compat`).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, List


def repeat_storeys(graph, geometry: Dict[str, Any]) -> Dict[str, int]:
    """Add to ``graph`` the rooms and contents of every storey that repeats one.

    ``geometry`` is the ``geometry.json`` document: its ``metadata.levels`` says
    which storeys repeat which, and its rooms which storey each is on. Returns
    how much was added. A second call adds nothing.
    """
    made = {"storeys": 0, "rooms": 0, "objects": 0, "lights": 0}
    levels = (geometry.get("metadata") or {}).get("levels") or []
    copies = [l for l in levels if l.get("repeats") and l.get("suffix")]
    if not copies:
        return made

    level_of = {str(r.get("id")): r.get("level_id") for r in geometry.get("rooms") or []}
    known = {r.id for r in graph.rooms}

    def on(level_id: str, items) -> List[Any]:
        return [x for x in items if x.room_id and level_of.get(x.room_id) == level_id]

    plans: Dict[str, tuple] = {}
    for original in {l["repeats"] for l in copies}:
        objects = on(original, graph.objects)
        ids = {o.id for o in objects}
        plans[original] = (
            [r for r in graph.rooms if level_of.get(r.id) == original],
            objects,
            on(original, graph.lights),
            on(original, graph.openings),
            [r for r in graph.relationships if r.subject in ids and r.object in ids],
        )
    ceiling = {l.get("id"): l.get("ceiling_height") for l in levels}

    for level in copies:
        end = level["suffix"]
        rooms, objects, lights, openings, relations = plans[level["repeats"]]
        if not rooms or rooms[0].id + end in known:
            continue
        # A top storey has no floor over it, so its ceiling is a slab higher.
        above, own = ceiling.get(level["id"]), ceiling.get(level["repeats"])
        lift = float(above) - float(own) if above and own else 0.0

        def renamed(item) -> str:
            """``r7__proc_bed_0`` in room ``r7.l3`` is ``r7.l3__proc_bed_0``."""
            room = item.room_id
            if room and item.id.startswith(room + "__"):
                return room + end + item.id[len(room):]
            return item.id + end

        names = {o.id: renamed(o) for o in objects}
        graph.rooms.extend(
            replace(r, id=r.id + end, ceiling_height=round(r.ceiling_height + lift, 4),
                    connected_to=[c + end for c in r.connected_to])
            for r in rooms)
        graph.objects.extend(
            replace(o, id=names[o.id], room_id=o.room_id + end,
                    position=replace(o.position), dimensions=replace(o.dimensions),
                    support_id=names.get(o.support_id, o.support_id),
                    flags=list(o.flags), source_images=list(o.source_images))
            for o in objects)
        graph.lights.extend(
            replace(x, id=renamed(x), room_id=x.room_id + end,
                    position=replace(x.position, z=round(
                        x.position.z + (lift if x.mounting == "ceiling" else 0.0), 4)),
                    source_images=list(x.source_images))
            for x in lights)
        graph.openings.extend(
            replace(o, id=o.id + end, room_id=o.room_id + end) for o in openings)
        graph.relationships.extend(
            replace(r, subject=names[r.subject], object=names[r.object]) for r in relations)
        made["storeys"] += 1
        made["rooms"] += len(rooms)
        made["objects"] += len(objects)
        made["lights"] += len(lights)
    return made
