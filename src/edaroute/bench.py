"""The testbench: every Cypress PCB benchmark, scored the same way, so an advance in placement or routing shows as a number.

Placement metrics, from the Bookshelf files alone:
  hpwl_mm        half-perimeter wirelength over all nets
  mst_mm         spanning-tree wirelength, a tighter floor for nets with many pins
  crossings      pairs of spanning-tree edges of different nets that cross: each is a via or a detour on a two-layer
                 board, so it's the placement's routing debt
  rudy_peak      RUDY demand over a tile's supply at the worst tile (layers / track pitch), and `rudy_overflow`, the sum
                 over 1. RUDY reads low.

Two suites. `released` is the 20 boards in benchmarks/, scored on placement only. `routed` is the ten boards in
artifacts/benchmarks/small-N/bookshelf, whose KiCad routes Cypress also ships with a net report
(artifacts/kicad/smallN-nets.csv): routed_mm, vias, unrouted_nets (nets with two or more pads and no track). The two
suites are different designs under the same names. The routed KiCad boards also carry their own, much tighter placement
(small-7's parts span 14 x 8 mm there against about 200 mm in its .pl), so routed_mm is a baseline for routing those
KiCad boards, not for the .pl placement scored beside it.

All lengths assume UNIT_MM; see bookshelf.py.
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path

import numpy as np

from . import bookshelf
from .bookshelf import UNIT_MM

ROOT = Path(__file__).resolve().parents[2]
CYPRESS = ROOT / "third_party" / "Cypress"


def _order(p: Path):
    n = p.parent.name if p.parent.name.startswith("small-") else p.parent.parent.name
    return int(n.split("-")[1])


def benchmarks(root: Path = CYPRESS) -> dict[str, list[Path]]:
    """Each suite's .aux files, in numeric order."""
    released = sorted((root / "benchmarks").glob("small-*/*.aux"), key=_order)
    routed = sorted((root / "artifacts" / "benchmarks").glob("small-*/bookshelf/*.aux"), key=_order)
    if not released:
        raise FileNotFoundError(f"no benchmarks under {root}/benchmarks: run scripts/fetch_third_party.sh")
    return {"released": released, "routed": routed}


def _mst_edges(points):
    if len(points) < 2:
        return []
    pts = np.asarray(points, float)
    inside = np.zeros(len(pts), bool)
    inside[0] = True
    best = np.hypot(*(pts - pts[0]).T)
    parent = np.zeros(len(pts), int)
    edges = []
    for _ in range(len(pts) - 1):
        cand = np.where(inside, np.inf, best)
        j = int(np.argmin(cand))
        edges.append((tuple(pts[parent[j]]), tuple(pts[j])))
        inside[j] = True
        d = np.hypot(*(pts - pts[j]).T)
        closer = d < best
        parent[closer] = j
        best = np.minimum(best, d)
    return edges


def _crossings(edges_by_net) -> int:
    """Pairs of edges from different nets that cross, swept in x so it stays near linear on sparse boards."""
    segs = [(min(a[0], b[0]), max(a[0], b[0]), a, b, i) for i, edges in enumerate(edges_by_net) for a, b in edges]
    segs.sort()
    count, active = 0, []
    for s in segs:
        active = [t for t in active if t[1] >= s[0]]
        for t in active:
            if t[4] != s[4] and _cross(s[2], s[3], t[2], t[3]):
                count += 1
        active.append(s)
    return count


def _cross(a, b, c, d) -> bool:
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    d1, d2, d3, d4 = side(c, d, a), side(c, d, b), side(a, b, c), side(a, b, d)
    return d1 * d2 < 0 and d3 * d4 < 0


def rudy(design, layers: int = 2, pitch_mm: float = 0.4, tile_mm: float = 2.0) -> np.ndarray:
    """RUDY utilisation per tile: each net's half-perimeter spread over its box, over the tile's track supply."""
    x0, y0, x1, y1 = (v * UNIT_MM for v in design.bbox())
    nx, ny = int((x1 - x0) / tile_mm) + 1, int((y1 - y0) / tile_mm) + 1
    demand = np.zeros((nx, ny))
    for net in design.nets:
        pts = [tuple(v * UNIT_MM for v in design.pin_xy(p)) for p in net.pins if p.node in design.nodes]
        if len(pts) < 2:
            continue
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        bw, bh = max(max(xs) - min(xs), tile_mm / 2), max(max(ys) - min(ys), tile_mm / 2)
        density = ((max(xs) - min(xs)) + (max(ys) - min(ys))) / (bw * bh)
        cx0, cy0 = (min(xs) + max(xs) - bw) / 2, (min(ys) + max(ys) - bh) / 2
        for i in range(max(0, int((cx0 - x0) / tile_mm)), min(nx, int((cx0 + bw - x0) / tile_mm) + 1)):
            ox = max(0.0, min(cx0 + bw, x0 + (i + 1) * tile_mm) - max(cx0, x0 + i * tile_mm))
            for j in range(max(0, int((cy0 - y0) / tile_mm)), min(ny, int((cy0 + bh - y0) / tile_mm) + 1)):
                oy = max(0.0, min(cy0 + bh, y0 + (j + 1) * tile_mm) - max(cy0, y0 + j * tile_mm))
                demand[i, j] += density * ox * oy / tile_mm ** 2
    return demand / (layers / pitch_mm)


def score(design, layers: int = 2) -> dict:
    hpwl = mst = 0.0
    edges_by_net = []
    pins = 0
    for net in design.nets:
        pts = [design.pin_xy(p) for p in net.pins if p.node in design.nodes]
        pins += len(pts)
        if len(pts) < 2:
            continue
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        hpwl += (max(xs) - min(xs)) + (max(ys) - min(ys))
        edges = _mst_edges(pts)
        mst += sum(math.dist(a, b) for a, b in edges)
        edges_by_net.append(edges)
    util = rudy(design, layers)
    return {"nodes": len(design.nodes), "nets": len(design.nets), "pins": pins,
            "hpwl_mm": round(hpwl * UNIT_MM, 1), "mst_mm": round(mst * UNIT_MM, 1),
            "crossings": _crossings(edges_by_net),
            "rudy_peak": round(float(util.max()), 3), "rudy_overflow": round(float(np.maximum(util - 1, 0).sum()), 3)}


def routed_baseline(name: str, root: Path = CYPRESS) -> dict | None:
    """Cypress's routed board for this benchmark, from its KiCad net report, if it ships one."""
    report = root / "artifacts" / "kicad" / f"{name.replace('-', '')}-nets.csv"
    if not report.exists():
        return None
    routed = vias = unrouted = 0
    with report.open() as f:
        for row in csv.DictReader(f, delimiter=";"):
            length = float(row["Track Length (mm)"])
            routed += length
            vias += int(row["Via Count"])
            unrouted += int(row["Pad Count"]) >= 2 and length == 0
    return {"routed_mm": round(routed, 1), "vias": vias, "unrouted_nets": unrouted}


def run(root: Path = CYPRESS, out: Path | None = None) -> list[dict]:
    rows = []
    for suite, files in benchmarks(root).items():
        for aux in files:
            name = f"small-{_order(aux)}"
            row = {"suite": suite, "benchmark": name, "design": aux.stem, **score(bookshelf.read(aux))}
            if suite == "routed":
                row.update(routed_baseline(name, root) or {})
            rows.append(row)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"unit_mm": UNIT_MM, "unit_note": "assumed from part sizes", "rows": rows}, indent=1))
    return rows
