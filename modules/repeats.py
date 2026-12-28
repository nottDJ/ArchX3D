"""
ArchX3D — Storeys that repeat another
=====================================
One plan titled ``TYPICAL FLOOR PLAN (1ST TO 9TH FLOOR)`` is nine storeys. In
``building.json`` each is a full level, and every one but the lowest carries
``repeats``: the id of the level it is a copy of.

A person reviews that plan once. Showing the same forty rooms nine times invites
nine different answers to one question, and the builder shares the meshes of
such storeys precisely because they are alike. So the review shows the storey
that was drawn, and this module gives every copy what was decided there.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Set, Tuple


@dataclass
class Copy:
    """One repeated storey: how its ids answer to those of the original's."""

    level_id: str
    original_id: str
    rooms: Dict[str, str] = field(default_factory=dict)      # original -> copy
    walls: Dict[str, str] = field(default_factory=dict)


def _centre(room: Dict[str, Any]) -> Tuple[float, float]:
    x, y = room.get("centroid") or (0.0, 0.0)
    return float(x), float(y)


def copies(building: Dict[str, Any]) -> List[Copy]:
    """The repeated storeys of a ``building.json``, matched room to room.

    A copy has the original's geometry, so its rooms are matched by where they
    are, not by the order they happen to be written in.
    """
    out: List[Copy] = []
    for b in building.get("buildings") or []:
        levels = {l.get("id"): l for l in b.get("levels") or []}
        for level in b.get("levels") or []:
            original = levels.get(level.get("repeats"))
            if original is None:
                continue
            pairs = Copy(level_id=level["id"], original_id=original["id"])
            left = list(level.get("rooms") or [])
            for room in original.get("rooms") or []:
                if not left:
                    break
                x, y = _centre(room)
                twin = min(left, key=lambda r: abs(_centre(r)[0] - x) + abs(_centre(r)[1] - y))
                left.remove(twin)
                pairs.rooms[room["id"]] = twin["id"]
            for mine, theirs in zip(original.get("walls") or [], level.get("walls") or []):
                pairs.walls[mine["id"]] = theirs["id"]
            out.append(pairs)
    return out


def copied_rooms(building: Dict[str, Any]) -> Set[str]:
    return {room for c in copies(building) for room in c.rooms.values()}


def _alike(a, b) -> bool:
    return a.room_id is not None and getattr(a, "category", getattr(a, "kind", "")) == \
        getattr(b, "category", getattr(b, "kind", "")) and \
        abs(a.position.x - b.position.x) < 1e-3 and abs(a.position.y - b.position.y) < 1e-3


def _state(graph, room_id: str) -> Tuple:
    room = graph.room_by_id(room_id)
    return (room.to_dict() if room else None,
            [o.to_dict() for o in graph.objects if o.room_id == room_id],
            [x.to_dict() for x in graph.lights if x.room_id == room_id])


#: What a room is by its place in the building, which a copy keeps.
_PLACE = ("id", "polygon", "bounds_min", "bounds_max", "area", "wall_ids", "connected_to",
          "ceiling_height", "keep_clear", "open_above")


def _copied_id(item, pair: Copy) -> str:
    """As :mod:`modules.furnish.repeats` names a copy: ``r7__proc_bed_0`` on
    the storey whose rooms end in ``.l3`` is ``r7.l3__proc_bed_0``."""
    room, twin = item.room_id, pair.rooms[item.room_id]
    end = twin[len(room):] if twin.startswith(room) else "_" + pair.level_id
    if item.id.startswith(room + "__"):
        return room + end + item.id[len(room):]
    return item.id + end


def mirror(before, after, pairs: Iterable[Copy]) -> List[str]:
    """Give each copied storey what changed on its original. Returns their ids.

    ``before`` and ``after`` are scene graphs either side of an edit; ``after``
    is changed in place. Rooms nobody touched are left exactly as they are, and
    a piece that was already on both storeys keeps its id on both.
    """
    changed: List[str] = []
    for pair in pairs:
        touched = [o for o, c in pair.rooms.items()
                   if after.room_by_id(c) is not None and _state(before, o) != _state(after, o)]
        if not touched:
            continue
        changed.append(pair.level_id)
        ids: Dict[str, str] = {}
        taken = {o.id for o in after.objects} | {x.id for x in after.lights}
        for name in ("objects", "lights"):
            for original in touched:
                old = [x for x in getattr(before, name) if x.room_id == pair.rooms[original]]
                for item in (x for x in getattr(before, name) if x.room_id == original):
                    twin = next((x for x in old if _alike(item, x)), None)
                    if twin is not None:
                        ids[item.id] = twin.id
                        old.remove(twin)

        gone: Set[str] = set()
        for name in ("objects", "lights"):
            items = getattr(after, name)
            theirs = {pair.rooms[o] for o in touched}
            gone |= {x.id for x in items if x.room_id in theirs}
            kept = [x for x in items if x.room_id not in theirs]
            added = []
            for item in (x for x in items if x.room_id in touched):
                new = copy.deepcopy(item)
                new.id = ids.get(item.id) or _copied_id(item, pair)
                base, n = new.id, 2
                while item.id not in ids and new.id in taken:
                    new.id = "%s_%d" % (base, n)
                    n += 1
                taken.add(new.id)
                ids[item.id] = new.id
                new.room_id = pair.rooms[item.room_id]
                if name == "lights" and item.mounting == "ceiling":
                    # A top storey has no floor over it: its ceiling is higher.
                    new.position.z = round(
                        item.position.z + after.room_by_id(new.room_id).ceiling_height
                        - after.room_by_id(item.room_id).ceiling_height, 4)
                added.append(new)
            setattr(after, name, kept + added)
        for item in after.objects:
            if item.room_id in {pair.rooms[o] for o in touched}:
                item.support_id = ids.get(item.support_id, item.support_id)
                item.wall_id = pair.walls.get(item.wall_id, item.wall_id)
        after.relationships = [r for r in after.relationships
                               if r.subject not in gone and r.object not in gone]
        ours = {o.id for o in after.objects if o.room_id in touched}
        for rel in list(after.relationships):
            if rel.subject in ours and rel.subject in ids:
                twin = copy.deepcopy(rel)
                twin.subject = ids[rel.subject]
                twin.object = ids.get(rel.object, rel.object)
                after.relationships.append(twin)
        for original in touched:
            source, target = after.room_by_id(original), after.room_by_id(pair.rooms[original])
            for name in source.__dataclass_fields__:
                if name not in _PLACE:
                    setattr(target, name, copy.deepcopy(getattr(source, name)))
    return changed


def edits_a_copy(edits: Dict[str, Any], graph, pairs: Iterable[Copy]) -> bool:
    """Whether an edit names a room, piece or light on a repeated storey."""
    rooms = {c for pair in pairs for c in pair.rooms.values()}
    if not rooms:
        return False
    theirs = rooms | {x.id for x in (*graph.objects, *graph.lights) if x.room_id in rooms}

    def names(value: Any) -> bool:
        if isinstance(value, dict):
            return any(k in theirs or names(v) for k, v in value.items())
        if isinstance(value, (list, tuple)):
            return any(names(v) for v in value)
        return isinstance(value, str) and value in theirs
    return names(edits)
