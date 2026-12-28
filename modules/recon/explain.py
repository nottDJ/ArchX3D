"""
ArchX3D — A refusal in plain words
==================================
A drawing that cannot be turned into a building is refused with failures
written for whoever debugs the engine: ``92% of the reconstructed wall length
encloses no room at all``. The person holding the drawing needs two other
things: what is wrong with it, and what to do. This module turns the one into
the other.

It reads what the engine said and decides nothing. A failure it has no words
for is passed on as it stands, so a new check is never hidden by an old
explanation.
"""

from __future__ import annotations

import re
from typing import Dict, List, Sequence, Tuple

_CHECK_LAYERS = ("In your CAD program, make sure the layers with the walls are switched on "
                 "and not frozen, then save the drawing again.")
_UNITS = "Under Drawing settings, set the unit the plan is drawn in, and analyse it again."

#: ``(pattern, title, reason, what to do)``, the most specific first.
_RULES: Sequence[Tuple[str, str, str, Tuple[str, ...]]] = (
    (r"is a DWG", "This file is a DWG",
     "It has a .dxf name, but it is a DWG inside.",
     ("Give it a .dwg name and add it again, or save it as DXF from your CAD program.",)),
    (r"not a readable DXF", "This file cannot be read",
     "It is damaged, or it is not a DXF drawing.",
     ("Open it in your CAD program, run AUDIT or RECOVER, and save it as a new DXF.",)),
    (r"only entity types a plan is not read from",
     "This drawing holds a 3D model, not a floor plan",
     "It contains solids or meshes and no plan lines.",
     ("Export a 2D plan of each floor from your modelling program as DXF.",)),
    (r"contains no line work", "There is no floor plan in this drawing",
     "It has no lines in it at all.",
     ("If the plan is attached as an external reference (xref), bind it into the drawing "
      "and save again.",
      "Check that you picked the file with the plan, not a title sheet.")),
    (r"scale is almost certainly wrong|proportions are not a building's",
     "The size of this plan does not make sense",
     "Read in the unit the drawing seems to use, its walls and rooms are not the size "
     "of a building's.",
     (_UNITS,)),
    (r"encloses no room|do not enclose any space|no rooms were found",
     "The walls do not close into rooms",
     "Lines were found, but they do not go around any space.",
     (_CHECK_LAYERS,
      "Look for walls that stop short of each other, and close the gaps.",
      "If this is an elevation, a section or a site plan, use the floor plan instead.")),
    (r"unrelated strokes|never joined into construction|made up by gap repair|"
     r"belongs to no building",
     "The lines in this drawing do not form walls",
     "They lie apart or in all directions, unlike the walls of a plan.",
     ("Check that the file holds a floor plan and not a detail, a map or a schedule.",
      _CHECK_LAYERS)),
    (r"no building could be reconstructed|no walls", "No walls were found",
     "The drawing has lines, but none of them could be recognised as walls.",
     (_CHECK_LAYERS,
      "If the walls share a layer with furniture or notes, move them to one of their own, "
      "named WALL.")),
)


def refusal(failures: Sequence[str], stage: str = "") -> Dict[str, object]:
    """``{"title", "reason", "steps", "detail"}`` for a refused drawing."""
    failures = [str(f) for f in failures if f]
    for pattern, title, reason, steps in _RULES:
        if any(re.search(pattern, f) for f in failures):
            return {"title": title, "reason": reason, "steps": list(steps),
                    "detail": failures}
    first = failures[0] if failures else "no reason was recorded"
    return {"title": "This drawing could not be turned into a building",
            "reason": first[:1].upper() + first[1:].rstrip(".") + ".",
            "steps": [_CHECK_LAYERS, _UNITS], "detail": failures}


def sentence(told: Dict[str, object]) -> str:
    """The refusal in one line, for a log and for a project's history."""
    steps: List[str] = list(told.get("steps") or [])
    return " ".join(["%s." % told["title"], str(told["reason"]), *steps[:1]])
