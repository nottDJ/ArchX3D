"""Doors and windows for testing, and an independent reading of where they went.

``building()`` is a model with a leaf for every combination of hinge end, side,
wall direction and wall thickness, on two storeys placed apart on the sheet.
``measure()`` reads an exported GLB and works out, from the model and the written
contract alone, where each leaf's hinge and free edge ought to be. It shares no
code with the builder, so the two can disagree.
"""

from __future__ import annotations

import json
import math
import struct
from typing import Dict, List, Tuple

#: What the contract allows between a leaf's hinge and the edge of its opening:
#: 35 mm of lining and a 3 mm gap, to within a tenth of a millimetre.
HINGE_INSET = 0.038

COMBINATIONS = [(h, s) for h in ("start", "end") for s in ("left", "right")]
THICKNESSES = (0.10, 0.20, 0.30, 0.46)


def leaf(hinge, side, width, angle=90.0, source="drawn"):
    return {"hinge": hinge, "side": side, "width": width, "angle": angle,
            "source": source}


def opening(oid, wall, offset, width, *, kind="door", operation=None, leaves=None,
            height=2.03, sill=0.0, classification=None):
    o = {"id": oid, "wall_id": wall["id"], "kind": kind, "offset": offset,
         "width": width, "height": height, "sill_height": sill,
         "thickness": wall["thickness"],
         "classification": classification or {"garage": "garage_door",
                                              "cased": "unknown_opening"}.get(kind, kind)}
    if operation is not None:
        o["operation"] = operation
    if leaves is not None:
        o["leaves"] = leaves
    return o


def wall(wid, start, angle_deg, length, thickness):
    a = math.radians(angle_deg)
    return {"id": wid, "start": list(start), "thickness": thickness,
            "end": [start[0] + length * math.cos(a), start[1] + length * math.sin(a)]}


def level(level_id="b1.l0", elevation=0.0, placement=(0.0, 0.0), shift=(0.0, 0.0)):
    """One storey: a fan of walls, each with every way a door can hang."""
    walls, openings = [], []
    for k in range(8):
        w = wall("w%d" % k, (shift[0] + 14.0 * (k % 4), shift[1] + 14.0 * (k // 4)),
                 k * 45.0 + 10.0, 8.0, THICKNESSES[k % 4])
        walls.append(w)
        for j, (hinge, side) in enumerate(COMBINATIONS):
            openings.append(opening("s%d_%d" % (k, j), w, 1.2 + 1.8 * j, 0.9,
                                    operation="swing", leaves=[leaf(hinge, side, 0.9)]))
    w = wall("w8", (shift[0], shift[1] - 16.0), 0.0, 50.0, 0.25)
    walls.append(w)
    openings += [
        opening("pair", w, 2.0, 1.6, operation="swing",
                leaves=[leaf("start", "right", 0.8), leaf("end", "right", 0.8)]),
        opening("slide", w, 6.0, 1.0, operation="slide", leaves=[leaf("start", "left", 1.0, 0.0)]),
        opening("patio", w, 10.0, 2.4, operation="slide", leaves=[leaf("end", "right", 1.2, 0.0)]),
        opening("garage", w, 16.0, 4.8, kind="garage", operation="overhead", height=2.13,
                leaves=[leaf("start", "left", 4.8)]),
        opening("rightgarage", w, 33.0 + 3.0, 0.9, kind="garage", operation="overhead",
                height=2.13, leaves=[leaf("start", "right", 0.9, 0.0)]),
        opening("bareslide", w, 19.6, 0.8, operation="slide", leaves=[]),
        opening("bifold", w, 22.4, 0.9, leaves=[]),
        opening("plain", w, 21.0, 0.9),
        opening("wide", w, 24.0, 1.8),
        opening("sidelight", w, 28.0, 1.8, operation="swing",
                leaves=[leaf("start", "left", 0.9)]),
        opening("fixeddoor", w, 31.0, 0.9, operation="fixed", leaves=[]),
        opening("maybe", w, 33.0, 0.9, classification="probable_door"),
        opening("hole", w, 34.6, 0.9, kind="cased"),
        opening("casement", w, 38.0, 0.7, kind="window", height=1.12, sill=0.91),
        opening("bay", w, 42.0, 3.0, kind="window", height=1.12, sill=0.91),
        opening("drawnwindow", w, 45.0, 1.2, kind="window", height=1.12, sill=0.91,
                operation="swing",
                leaves=[leaf("start", "left", 0.6), leaf("end", "left", 0.6)]),
        opening("sliding", w, 48.0, 1.8, kind="window", height=1.12, sill=0.91,
                operation="slide", leaves=[leaf("start", "left", 0.9)]),
    ]
    next(o for o in openings if o["id"] == "bifold")["swing"] = "bifold"
    return {"id": level_id, "index": int(elevation > 0), "elevation": elevation,
            "placement": list(placement), "height": 3.0, "rooms": [],
            "footprint_parts": [], "walls": walls, "openings": openings}


def building():
    """Two storeys whose openings have the same ids, drawn 60 m apart."""
    return {"buildings": [{"id": "b1", "levels": [
        level("b1.l0"),
        level("b1.l1", 3.0, (-60.0, 4.0), (60.0, -4.0))]}],
        "units": {"unit_name": "metres"},
        "validation": {"ok": True, "status": "VALID"}}


def add_leaves(model: dict) -> dict:
    """Leaves in the contract's form on a reconstructed model that has none.

    Every hinge end and side comes up in turn, and every other wall is turned
    round, so walls run both ways.
    """
    turn = 0
    for b in model["buildings"]:
        for lv in b["levels"]:
            flipped = {}
            for k, w in enumerate(lv["walls"]):
                if k % 2:
                    w["start"], w["end"] = w["end"], w["start"]
                    if w.get("node_ids"):
                        w["node_ids"] = list(reversed(w["node_ids"]))
                    flipped[w["id"]] = math.dist(w["start"], w["end"])
            for o in lv["openings"]:
                if o["wall_id"] in flipped:
                    o["offset"] = flipped[o["wall_id"]] - o["offset"]
                if o["classification"] == "door":
                    hinge, side = COMBINATIONS[turn % 4]
                    turn += 1
                    o["operation"] = "swing"
                    o["leaves"] = ([leaf(hinge, side, o["width"])] if o["width"] <= 1.25
                                   else [leaf("start", side, o["width"] / 2),
                                         leaf("end", side, o["width"] / 2)])
    return model


# ---------------------------------------------------------------------------
# Reading it back
# ---------------------------------------------------------------------------

def read_glb(path) -> dict:
    with open(path, "rb") as fh:
        data = fh.read()
    size, = struct.unpack_from("<I", data, 12)
    return json.loads(data[20:20 + size])


def _turn(q, v):
    x, y, z, w = q
    tx, ty, tz = (2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]),
                  2 * (x * v[1] - y * v[0]))
    return (v[0] + w * tx + y * tz - z * ty, v[1] + w * ty + z * tx - x * tz,
            v[2] + w * tz + x * ty - y * tx)


def leaves_of(doc: dict) -> List[dict]:
    """Every moving leaf, with where the viewer would put its edges.

    ``hinge``, ``shut`` and ``open`` are the hinge axis and the free edge at the
    bottom of the leaf, in plan metres with height last. Opening it is done the
    way the contract says the viewer does: about, or along, the node's own axes.
    """
    out = []
    children = {c for n in doc["nodes"] for c in n.get("children", [])}
    for i, n in enumerate(doc["nodes"]):
        e = n.get("extras") or {}
        if "archx3d_motion" not in e:
            continue
        assert i not in children, "a leaf is placed by its own transform alone"
        t = n.get("translation", [0.0, 0.0, 0.0])
        q = n.get("rotation", [0.0, 0.0, 0.0, 1.0])
        assert n.get("scale", [1, 1, 1]) == [1, 1, 1]
        acc = [doc["accessors"][p["attributes"]["POSITION"]]
               for p in doc["meshes"][n["mesh"]]["primitives"]]
        lo = [min(a["min"][k] for a in acc) for k in range(3)]
        hi = [max(a["max"][k] for a in acc) for k in range(3)]

        height = hi[1]

        def plan(p):
            x, y, z = _turn(q, p)
            return (x + t[0], -(z + t[2]), y + t[1])

        width = hi[0]
        moved = [width, 0.0, 0.0]
        root = [0.0, 0.0, 0.0]
        head = [[0.0, height, 0.0]] * 3
        if e["archx3d_motion"] == "swing":
            a = math.radians(e["archx3d_open_angle"])
            moved = [width * math.cos(a), 0.0, -width * math.sin(a)]    # about +Y
        elif e["archx3d_motion"] == "slide":
            moved[0] += e["archx3d_slide_m"]
            root[0] += e["archx3d_slide_m"]
        else:
            # Up and over: turned about its own +X while the origin rises.
            head = []
            for part in (0.0, 0.5, 1.0):
                a = math.radians(e["archx3d_tilt_deg"]) * part
                rise = e["archx3d_lift_m"] * (1.0 - math.cos(abs(a)))
                head.append([0.0, rise + height * math.cos(a), height * math.sin(a)])
            moved[1] += rise
            root[1] += rise
        out.append({"name": n["name"], "extras": e, "width": width, "low": lo[0],
                    "height": hi[1], "hinge": plan((0.0, 0.0, 0.0)),
                    "shut": plan((width, 0.0, 0.0)), "open": plan(moved),
                    "parked": plan(root),
                    "head": [plan(p) for p in head]})
    return out


def measure(glb, model: dict) -> Dict[str, object]:
    """Worst errors, in millimetres, of every leaf against the model."""
    index = {}
    for b in model["buildings"]:
        for lv in b["levels"]:
            walls = {w["id"]: w for w in lv["walls"]}
            for o in lv["openings"]:
                index[(lv["id"], o["id"])] = (lv, walls[o["wall_id"]], o)
    worst = {"hinge_along": 0.0, "hinge_face": 0.0, "leaf_bottom": 0.0,
             "outside_hole": 0.0, "free_edge_shut": 0.0, "free_edge_open": 0.0,
             "overhead_head": 0.0}
    counted: Dict[Tuple[str, str], int] = {}
    per_level: Dict[str, int] = {}
    for item in leaves_of(read_glb(glb)):
        e = item["extras"]
        lv, w, o = index[(e["archx3d_level"], e["archx3d_opening"])]
        px, py = lv["placement"]
        base = lv["elevation"]
        length = math.dist(w["start"], w["end"])
        d = ((w["end"][0] - w["start"][0]) / length, (w["end"][1] - w["start"][1]) / length)
        n = (-d[1], d[0])

        def on_wall(p):
            x, y = p[0] - w["start"][0] - px, p[1] - w["start"][1] - py
            return x * d[0] + y * d[1], x * n[0] + y * n[1], p[2] - base

        def note(key, value):
            worst[key] = max(worst[key], value * 1000.0)

        u0, u1 = o["offset"] - o["width"] / 2, o["offset"] + o["width"] / 2
        z0, z1 = o["sill_height"], o["sill_height"] + o["height"]
        hu, hv, hz = on_wall(item["hinge"])
        su, _sv, _sz = on_wall(item["shut"])
        note("outside_hole", max(u0 - min(hu, su), max(hu, su) - u1, z0 - hz,
                                 hz + item["height"] - z1, 0.0, -item["low"]))
        counted[(e["archx3d_level"], e["archx3d_opening"])] = \
            counted.get((e["archx3d_level"], e["archx3d_opening"]), 0) + 1
        per_level[lv["id"]] = per_level.get(lv["id"], 0) + 1
        if e["archx3d_motion"] == "overhead":
            # The top edge never leaves head height, goes a whole leaf inwards
            # (the drawn side, there being no rooms here), and ends up flat.
            inwards = -1 if (o.get("leaves") or [{}])[0].get("side") == "right" else 1
            tops = [on_wall(p) for p in item["head"]]
            for part, (_u, v, z) in zip((0.0, 0.5, 1.0), tops):
                note("overhead_head", abs(z - (hz + item["height"])))
                if not lv["rooms"]:
                    note("overhead_head", abs(v - hv - inwards * item["height"]
                                              * math.sin(math.radians(90.0 * part))))
            note("overhead_head", abs(on_wall(item["parked"])[2] - tops[2][2]))
        if e["archx3d_motion"] != "swing" or not o.get("leaves"):
            continue
        # Which of the drawn leaves this is: the one hinged at the nearer end.
        near = "start" if abs(hu - u0) < abs(hu - u1) else "end"
        drawn, = [l for l in o["leaves"] if l["hinge"] == near]
        side = 1 if drawn["side"] == "left" else -1
        inward = 1 if near == "start" else -1
        jamb = u0 if near == "start" else u1
        if o["kind"] == "door" and o["width"] >= 0.45:
            note("hinge_along", abs(hu - (jamb + inward * HINGE_INSET)))
            note("leaf_bottom", abs(hz - (z0 + 0.010)))
        note("hinge_face", abs(hv - side * w["thickness"] / 2))
        # From the contract: shut it lies along the wall, open it has turned by
        # the drawn angle towards the drawn side.
        turned = math.radians(drawn["angle"])
        for key, point, a in (("free_edge_shut", item["shut"], 0.0),
                              ("free_edge_open", item["open"], turned)):
            along = inward * item["width"] * math.cos(a)
            across = side * item["width"] * math.sin(a)
            want = (item["hinge"][0] + d[0] * along + n[0] * across,
                    item["hinge"][1] + d[1] * along + n[1] * across, item["hinge"][2])
            note(key, math.dist(point, want))
    return {"worst_mm": {k: round(v, 4) for k, v in worst.items()},
            "leaves": sum(counted.values()), "openings": counted, "per_level": per_level}
