"""
Geometric quality on the corpus, held to measured floors.

Every drawing in ``tests/corpus`` with a truth document is reconstructed and
measured (:mod:`modules.recon.metrics`), and the aggregates are compared with
floors set a little below what the engine measured when they were written
(see ``docs/CORPUS_REPORT.md``). A change that costs accuracy fails here with
the number that moved; a change that improves it should raise the floor.

The corpus and where each drawing comes from are described in
``tests/corpus/README.md``.
"""

import glob
import importlib.util
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_spec = importlib.util.spec_from_file_location(
    "corpus_evaluate", os.path.join(ROOT, "tools", "corpus", "evaluate.py"))
EV = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(EV)

CORPUS = sorted(p for p in glob.glob(os.path.join(ROOT, "tests", "corpus", "**", "*.dxf"),
                                     recursive=True)
                if os.path.exists(p[:-4] + ".truth.json"))

#: group -> metric -> floor (or exact value for accuracies that are all-or-nothing)
FLOORS = {
    "ResPlan": {
        # Recall raised 2026-12 when openings that fill the gap between two
        # walls, wide leaves and doors on displaced walls began to be kept
        # (tests/test_recon_recall.py): measured 0.969 / 0.992, was
        # 0.876 / 0.969.
        "door_precision": 0.99, "door_recall": 0.95,
        "window_precision": 0.99, "window_recall": 0.97,
        # Raised 2026-11 when rooms the walls bound but do not close began to
        # be recovered (topology._recover_bounded): measured 0.972 / 0.861.
        "room_recall": 0.95, "room_count_accuracy": 0.84,
        "footprint_iou_median": 0.97, "unit_accuracy": 1.0,
        "structure_accuracy": 0.97,
    },
    "buildingSMART Community Sample Test Files": {
        # Measured 0.995 / 0.915 / 1.0 / 0.842 after the same change, was
        # 0.981 / 0.901 / 0.992 / 0.766. The truth lists some openings of one
        # building two or three times over, so recall cannot reach 1.
        "door_precision": 0.98, "door_recall": 0.90,
        "window_precision": 0.98, "window_recall": 0.82,
        # Measured 0.947 recall and 0.971 footprint IoU after the same change.
        "room_recall": 0.92, "room_count_accuracy": 0.90,
        "footprint_iou_median": 0.95, "unit_accuracy": 1.0,
        "structure_accuracy": 1.0,
    },
    "ResPlan + OpenStreetMap (composed)": {
        # Measured 0.965 / 0.977 recall after the same change, was
        # 0.866 / 0.959.
        "door_precision": 0.98, "door_recall": 0.94,
        "window_precision": 0.99, "window_recall": 0.96,
        # Measured 0.922 / 0.906 / 0.984 after the same change (was
        # 0.756 / 0.866 / 0.850): composed sites lost the most rooms to it.
        "room_recall": 0.89, "room_count_accuracy": 0.88,
        "footprint_iou_median": 0.95, "unit_accuracy": 1.0,
        "structure_accuracy": 1.0,
    },
}


@pytest.fixture(scope="module")
def rows():
    if not CORPUS:
        pytest.skip("no corpus drawings")
    return [EV.run_one(p, None) for p in CORPUS]


def test_the_corpus_is_what_the_report_describes():
    names = [os.path.relpath(p, ROOT).replace("\\", "/") for p in CORPUS]
    assert sum(1 for n in names if "/residential/" in n) >= 20
    assert sum(1 for n in names if "/apartment/" in n) >= 10
    assert sum(1 for n in names if "/multistorey/" in n) >= 5
    assert sum(1 for n in names if "/multibuilding/" in n) >= 5
    assert sum(1 for n in names if "/siteplan/" in n) >= 5


def test_every_site_plan_separates_its_buildings(rows):
    wrong = [(r["file"], r["metrics"]["structure"]) for r in rows
             if "site_plan" in r.get("tags", [])
             and r["metrics"]["structure"]["buildings_found"]
             != r["metrics"]["structure"]["buildings_expected"]]
    assert not wrong, wrong


def test_nothing_in_the_corpus_is_refused_or_invalid(rows):
    bad = [(r["file"], r["status"], r.get("failures")) for r in rows
           if r["status"] in ("REFUSED", "INVALID")]
    assert not bad, bad


@pytest.mark.parametrize("dataset", sorted(FLOORS))
def test_quality_floors(rows, dataset):
    group = EV.aggregate([r for r in rows if r["dataset"] == dataset])
    assert group["drawings"] > 0, dataset
    short = {k: (group[k], floor) for k, floor in FLOORS[dataset].items()
             if group[k] is None or group[k] < floor}
    assert not short, "%s below floor (measured, floor): %s" % (dataset, short)


def test_every_real_multi_storey_building_resolves_exactly(rows):
    wrong = []
    for r in rows:
        if "multi_storey" not in r.get("tags", []):
            continue
        s = r["metrics"]["structure"]
        if (s["buildings_found"], s["levels_found"]) != (s["buildings_expected"],
                                                         s["levels_expected"]):
            wrong.append((r["file"], s))
    assert not wrong, wrong


def test_no_real_drawing_reports_a_false_door_rate_above_twelve_percent(rows):
    # Precision first: a false door is worse than an unknown opening.
    worst = []
    for r in rows:
        d = (r.get("metrics") or {}).get("openings", {}).get("door") or {}
        if d.get("reported", 0) >= 10 and (d.get("precision") or 0) < 0.88:
            worst.append((r["file"], d.get("precision")))
    assert not worst, worst
