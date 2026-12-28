"""
Measure the reconstruction engine across the corpus and write the report.

Runs every DXF that has a ``.truth.json`` beside it — the converted corpus in
``tests/corpus`` and the generated fixtures in ``tests/fixtures`` — computes
the geometric metrics in :mod:`modules.recon.metrics`, and aggregates them by
category and by drafting convention.

Usage::

    python tools/corpus/evaluate.py [--json results.json] [--markdown report.md]

Two families of figures come out. The first compares the model with a truth
document and says whether the building was *found*. The second, "exactness",
compares the model with the lines in the DXF itself and says whether what was
found stands *where it is drawn*, in millimetres; see
:mod:`modules.recon.exactness` for what each one measures.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import statistics
import sys
import time
from typing import Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from modules.recon import exactness  # noqa: E402
from modules.recon import read as cad_read  # noqa: E402
from modules.recon.ir import ReconstructionError  # noqa: E402
from modules.recon.metrics import evaluate, load_truth  # noqa: E402
from modules.recon.pipeline import reconstruct  # noqa: E402

SOURCES = [
    ("tests/corpus/**/*.dxf", None),
    ("tests/fixtures/plans/*.dxf", "generated"),
    ("tests/fixtures/multi/*.dxf", "generated-multi"),
    ("tests/fixtures/doors/*.dxf", "generated-doors"),
]


def files() -> List[tuple]:
    out = []
    for pattern, category in SOURCES:
        for path in sorted(glob.glob(os.path.join(ROOT, pattern), recursive=True)):
            if os.path.exists(path[:-4] + ".truth.json"):
                out.append((path, category))
    return out


def run_one(path: str, category: Optional[str], *, exact: bool = False) -> dict:
    truth = load_truth(path)
    src = truth.get("source") or {}
    row = {
        "file": os.path.relpath(path, ROOT).replace("\\", "/"),
        "category": category or src.get("category") or os.path.basename(os.path.dirname(path)),
        "style": src.get("style", "-"),
        "dataset": src.get("dataset", "generated"),
        "native_cad": bool(src.get("native_cad", False)),
        "tags": list(src.get("tags") or []),
    }
    t = time.perf_counter()
    try:
        d = reconstruct(path, strict=False)
    except ReconstructionError as exc:
        row.update({"status": "REFUSED", "stage": exc.stage,
                    "failures": exc.failures[:3], "seconds": round(time.perf_counter() - t, 3)})
        return row
    row["seconds"] = round(time.perf_counter() - t, 3)
    row["status"] = d.validation.get("status")
    row["confidence"] = (d.validation.get("quality") or {}).get("confidence")
    row["metrics"] = evaluate(d, truth)
    if exact:
        row["exactness"] = exactness.measure(d, cad_read.read(path), truth)
        # Every sample, so that groups are distributions of samples and not
        # averages of medians. Dropped before anything is written.
        row["_samples"] = row["exactness"].pop("_raw")
    return row


def _sum(rows, *keys):
    total = 0
    for r in rows:
        v = r.get("metrics") or {}
        for k in keys:
            v = (v or {}).get(k)
        total += v or 0
    return total


def _values(rows, *keys):
    out = []
    for r in rows:
        v = r.get("metrics") or {}
        for k in keys:
            v = (v or {}).get(k) if isinstance(v, dict) else None
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append(v)
    return out


def _ratio(n, d):
    return round(n / d, 4) if d else None


def _med(vals):
    return round(statistics.median(vals), 4) if vals else None


def _mean(vals):
    return round(statistics.fmean(vals), 4) if vals else None


def aggregate(rows: List[dict]) -> dict:
    ok = [r for r in rows if r.get("metrics")]
    units = [r["metrics"]["scale"]["unit_correct"] for r in ok
             if (r["metrics"].get("scale") or {}).get("unit_correct") is not None]
    structure = [r["metrics"]["structure"] for r in ok if r["metrics"].get("structure")]
    statuses: Dict[str, int] = {}
    for r in rows:
        statuses[r["status"]] = statuses.get(r["status"], 0) + 1
    return {
        "drawings": len(rows),
        "statuses": dict(sorted(statuses.items())),
        "door_precision": _ratio(_sum(ok, "openings", "door", "true_positive"),
                                 _sum(ok, "openings", "door", "reported")),
        "door_recall": _ratio(_sum(ok, "openings", "door", "true_positive"),
                              _sum(ok, "openings", "door", "truth")),
        "window_precision": _ratio(_sum(ok, "openings", "window", "true_positive"),
                                   _sum(ok, "openings", "window", "reported")),
        "window_recall": _ratio(_sum(ok, "openings", "window", "true_positive"),
                                _sum(ok, "openings", "window", "truth")),
        "doors_truth": _sum(ok, "openings", "door", "truth"),
        "windows_truth": _sum(ok, "openings", "window", "truth"),
        "opening_position_error_m": _mean(_values(ok, "openings", "door", "mean_position_error_m")
                                          + _values(ok, "openings", "window", "mean_position_error_m")),
        "room_recall": _ratio(_sum(ok, "rooms", "matched"), _sum(ok, "rooms", "truth_enclosed")),
        "room_count_accuracy": _mean(_values(ok, "rooms", "count_accuracy")),
        "room_area_error_median": _med(_values(ok, "rooms", "median_area_error")),
        # Against what the truth's own walls close off, not what its source lists
        # (see "Two readings of room" in modules/recon/metrics.py).
        "region_recall": _ratio(_sum(ok, "regions", "matched"), _sum(ok, "regions", "truth")),
        "region_precision": _ratio(_sum(ok, "regions", "supported"),
                                   _sum(ok, "regions", "reported")),
        "region_area_error_median": _med(_values(ok, "regions", "median_area_error")),
        "footprint_iou_with_named_rooms_median": _med(
            [v.get("iou_with_named_rooms", v.get("iou")) for v in
             ((r["metrics"].get("footprint") or {}) for r in ok)
             if v.get("iou") is not None]),
        "footprint_iou_mean": _mean(_values(ok, "footprint", "iou")),
        "footprint_iou_median": _med(_values(ok, "footprint", "iou")),
        "wall_position_error_m": _mean(_values(ok, "walls", "mean_position_error_m")),
        "wall_recall": _mean(_values(ok, "walls", "recall")),
        "wall_thickness_error_m": _med(_values(ok, "walls", "thickness_error_m")),
        "wall_length_error": _med(_values(ok, "walls", "length_error")),
        "unit_accuracy": _ratio(sum(1 for u in units if u), len(units)),
        "linear_scale_error_median": _med(_values(ok, "scale", "linear_scale_error")),
        "structure_accuracy": _ratio(sum(1 for s in structure
                                         if s["buildings_found"] == s["buildings_expected"]
                                         and s["levels_found"] == s["levels_expected"]),
                                     len(structure)),
        "seconds_total": round(sum(r["seconds"] for r in rows), 2),
        "seconds_max": max((r["seconds"] for r in rows), default=None),
    }


#: Exactness figures in the report, in reading order.
EXACT = [
    ("wall_face_mm", "wall face position, mm"),
    ("wall_thickness_mm", "wall thickness, mm"),
    ("opening_end_mm", "opening end against its drawn jamb, mm"),
    ("opening_width_mm", "opening width, mm"),
    ("opening_truth_position_mm", "opening position against truth, mm"),
    ("opening_truth_width_mm", "opening width against truth, mm"),
    ("room_edge_mm", "room edge, mm"),
    ("extent_mm", "overall extent of a storey, mm"),
    ("storey_placement_mm", "storey over storey, mm"),
    ("room_area_against_source_pct", "room area against the source's figure, %"),
    ("room_area_against_outline_pct", "room area against the source's outline, %"),
]


def pooled(rows: List[dict]) -> Dict[str, dict]:
    """Exactness over a group: the distribution of every sample in it."""
    out: Dict[str, dict] = {}
    for key, _title in EXACT:
        values = [v for r in rows for v in (r.get("_samples") or {}).get(key, ())]
        got = exactness.distribution(values, 100.0 if key.endswith("_pct") else 1000.0)
        if got:
            out[key] = got
    shares = [r["exactness"]["unsupported_share"] for r in rows
              if (r.get("exactness") or {}).get("unsupported_share") is not None]
    if shares:
        out["unsupported_share"] = _mean(shares)
    return out


def exact_markdown(exact: Dict[str, dict]) -> List[str]:
    lines = ["", "## Exactness: the model against the lines in the drawing", "",
             "`wall_position_error_m` above is kept for comparison with earlier "
             "reports. It is not how far walls are from where they were drawn: it "
             "samples each wall's centreline, which runs through every doorway, "
             "and measures the distance to a solid that has no wall there. The "
             "figures below compare the model with the drawn lines themselves: "
             "median / 95th percentile / worst.", "",
             "| group | " + " | ".join(t for _k, t in EXACT) + " |",
             "|" + "---|" * (len(EXACT) + 1)]
    for name, got in exact.items():
        cells = []
        for key, _title in EXACT:
            v = got.get(key)
            cells.append("%.3g / %.3g / %.4g" % (v["median"], v["p95"], v["max"])
                         if v else "-")
        lines.append("| %s | %s |" % (name, " | ".join(cells)))
    return lines


def markdown(rows: List[dict], groups: Dict[str, dict],
             exact: Optional[Dict[str, dict]] = None) -> str:
    cols = ["drawings", "statuses", "door_precision", "door_recall", "window_precision",
            "window_recall", "room_recall", "room_count_accuracy", "room_area_error_median",
            "region_recall", "region_precision", "region_area_error_median",
            "footprint_iou_median", "footprint_iou_with_named_rooms_median",
            "wall_position_error_m", "wall_recall",
            "wall_thickness_error_m", "unit_accuracy", "linear_scale_error_median",
            "structure_accuracy", "seconds_max"]
    lines = ["# ArchX3D reconstruction — corpus metrics", "",
             "Generated by `tools/corpus/evaluate.py`. Every figure is measured "
             "against ground truth; see `tests/corpus/README.md` for where each "
             "drawing comes from and what its truth means.", "",
             "| group | " + " | ".join(cols) + " |",
             "|" + "---|" * (len(cols) + 1)]
    for name, agg in groups.items():
        cells = []
        for c in cols:
            v = agg.get(c)
            cells.append(json.dumps(v).replace("|", "/") if isinstance(v, dict) else str(v))
        lines.append("| %s | %s |" % (name, " | ".join(cells)))
    if exact:
        lines += exact_markdown(exact)
    lines += ["", "## Per drawing", "",
              "| file | status | doors tp/truth/reported | windows tp/truth/reported | rooms matched/truth | walled regions matched/truth/invented | footprint IoU | wall recall | wall pos err m | unit ok | s |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        m = r.get("metrics") or {}
        o = m.get("openings") or {}
        d = o.get("door") or {}
        w = o.get("window") or {}
        rm = m.get("rooms") or {}
        rg = m.get("regions") or {}
        fp = m.get("footprint") or {}
        wl = m.get("walls") or {}
        sc = m.get("scale") or {}
        lines.append("| %s | %s | %s/%s/%s | %s/%s/%s | %s/%s | %s | %s | %s | %s | %s | %s |" % (
            r["file"], r["status"], d.get("true_positive", "-"), d.get("truth", "-"),
            d.get("reported", "-"), w.get("true_positive", "-"), w.get("truth", "-"),
            w.get("reported", "-"), rm.get("matched", "-"), rm.get("truth_enclosed", "-"),
            "%s/%s/%s" % (rg["matched"], rg["truth"], rg["reported"] - rg["supported"])
            if rg else "-",
            fp.get("iou", "-"), wl.get("recall", "-"), wl.get("mean_position_error_m", "-"),
            sc.get("unit_correct", "-"), r["seconds"]))
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default=os.path.join(ROOT, "tests", "corpus", "results.json"))
    ap.add_argument("--markdown", default=os.path.join(ROOT, "docs", "CORPUS_REPORT.md"))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    rows = [run_one(p, c, exact=True) for p, c in files()]
    groups: Dict[str, dict] = {"ALL": aggregate(rows)}
    for key in sorted({r["category"] for r in rows}):
        groups["category:" + key] = aggregate([r for r in rows if r["category"] == key])
    for key in sorted({r["style"] for r in rows if r["style"] != "-"}):
        groups["style:" + key] = aggregate([r for r in rows if r["style"] == key])
    for key in sorted({r["dataset"] for r in rows}):
        groups["dataset:" + key] = aggregate([r for r in rows if r["dataset"] == key])
    for key in sorted({t for r in rows for t in r.get("tags", [])}):
        groups["tag:" + key] = aggregate([r for r in rows if key in r.get("tags", [])])
    exact = {"ALL": pooled(rows)}
    for key in sorted({r["dataset"] for r in rows}):
        exact["dataset:" + key] = pooled([r for r in rows if r["dataset"] == key])
    for r in rows:
        r.pop("_samples", None)
    with open(args.json, "w", encoding="utf-8") as fh:
        json.dump({"groups": groups, "exactness": exact, "rows": rows}, fh, indent=1)
    with open(args.markdown, "w", encoding="utf-8") as fh:
        fh.write(markdown(rows, groups, exact))
    if not args.quiet:
        for name, agg in groups.items():
            print(name, json.dumps({k: v for k, v in agg.items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
