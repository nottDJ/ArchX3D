"""The same flat, drawn the many ways people draw (see make_variety.py)."""
import json
import os

import pytest

from modules.recon.pipeline import reconstruct

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "variety")
with open(os.path.join(HERE, "expected.json")) as f:
    EXPECTED = json.load(f)

#: Styles the engine does not handle yet, with what goes wrong. Strict: a fix
#: must delete its line here, so the list can only shrink.
KNOWN_GAPS = {
    "02_all_layer0": "windows need a named layer",
    "03_meaningless_layers": "windows need a named layer",
    "04_chinese": "windows need a named layer",
    "05_spanish": "windows need a named layer",
    "07_russian": "windows need a named layer",
    "11_mline": "MLINE walls are not read",
    "21_typical_1to9": "a typical floor is built once, as its own building",
    "22_typical_oddeven": "a typical floor is built once",
    "28_basement_mezz": "splits into two buildings",
    "29_paperspace_floors": "only one layout tab is read",
}


def measure(name):
    d = reconstruct(os.path.join(HERE, name + ".dxf"))
    d = d.to_dict() if hasattr(d, "to_dict") else d.as_dict()
    levels = [l for b in d["buildings"] for l in b["levels"]]
    kinds = [str(o.get("kind", o.get("type", ""))).lower()
             for l in levels for o in l.get("openings", [])]
    return {"b": len(d["buildings"]), "l": len(levels),
            "r": sum(len(l.get("rooms", [])) for l in levels),
            "d": sum("door" in k for k in kinds),
            "w": sum("window" in k for k in kinds)}


@pytest.mark.parametrize("name", [
    pytest.param(n, marks=pytest.mark.xfail(reason=KNOWN_GAPS[n], strict=True))
    if n in KNOWN_GAPS else n for n in sorted(EXPECTED)])
def test_buildings_storeys_rooms_doors_windows(name):
    assert measure(name) == EXPECTED[name]
