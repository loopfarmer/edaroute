"""ECO re-route: after a part swap, route again only the regions whose inputs changed, reusing the rest from a cache.

A part swap late in a board's life (a 10GbE PHY out, a 1GbE PHY in) used to mean routing the whole board
again, and a fresh route moves tracks nobody asked to move. Here the boundaries between regions stay
where the last route put them (the coarse route's crossings, saved as JSON), so a region whose own
parts and crossings are unchanged has the same inputs as before. Each region's inputs are written as
canonical JSON and hashed; a region whose hash is in the cache takes its old tracks back unchanged, and
only the rest are routed.

When the swap changes which regions a net reaches, the saved boundaries no longer fit it. Those nets are
named (`stale_nets`) and the coarse route runs again; the regions whose crossings moved then miss the cache
on their own, and the rest still hit.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .coarse_route import BoundaryCrossing, CapacityMesh, CoarseRouteResult, pathfinder_coarse_route
from .partition import RegionBox
from .regional import _GROUND_RE, RegionOutcome, RoutedSegment, region_terminals, route_single_region

ROUTER_KEY = "regional-grid-v2"     # change when the region router's output for the same inputs changes


def region_key(region: RegionBox, terminals: dict, signal_layers: Sequence[str], grid_step_mm: float | None,
               buses: dict | None = None) -> str:
    """sha256 of the region's inputs as canonical JSON bytes: its box, its terminals (rounded to 1 um) and the router's settings."""
    terms = {net: sorted((round(x, 3), round(y, 3), lyr) for x, y, lyr in pts) for net, pts in sorted(terminals.items())}
    doc = {"router": ROUTER_KEY, "box": [round(v, 3) for v in (region.x0, region.y0, region.x1, region.y1)],
           "terminals": terms, "layers": list(signal_layers), "grid": grid_step_mm,
           "buses": {k: sorted(v) for k, v in sorted((buses or {}).items())}}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class RegionCache:
    """Routed regions on disk, one JSON file per input hash. Only regions that routed completely are kept."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def get(self, key: str) -> RegionOutcome | None:
        f = self.root / f"{key}.json"
        if not f.is_file():
            return None
        d = json.loads(f.read_text())
        return RegionOutcome(region_id=d["region_id"], ok=True, segments=[RoutedSegment(**s) for s in d["segments"]])

    def put(self, key: str, outcome: RegionOutcome) -> None:
        if not outcome.ok:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / f"{key}.json.tmp"
        tmp.write_text(json.dumps({"region_id": outcome.region_id, "segments": [asdict(s) for s in outcome.segments]}))
        tmp.replace(self.root / f"{key}.json")


def save_boundaries(coarse: CoarseRouteResult, path: Path) -> None:
    Path(path).write_text(json.dumps({"crossings": {n: [asdict(c) for c in cs] for n, cs in coarse.crossings.items()},
                                      "net_paths": coarse.net_paths}, indent=1, sort_keys=True))


def load_boundaries(path: Path) -> CoarseRouteResult:
    d = json.loads(Path(path).read_text())
    return CoarseRouteResult(converged=True, iterations=0, overflow=0,
                             net_paths={n: list(v) for n, v in d.get("net_paths", {}).items()},
                             crossings={n: [BoundaryCrossing(**c) for c in cs] for n, cs in d["crossings"].items()},
                             congested_slots=[])


def stale_nets(coarse: CoarseRouteResult, region_nets: dict[str, list[int]]) -> list[str]:
    """Nets whose regions no longer match the saved crossings: a new net across regions, or one that left a region."""
    out = []
    for net, regs in region_nets.items():
        want = set(regs)
        crossed = {r for c in coarse.crossings.get(net, ()) for r in (c.region_a, c.region_b)}
        if (len(want) > 1 and not want <= crossed) or (crossed and not crossed <= want):
            out.append(net)
    return sorted(out)


@dataclass
class EcoResult:
    converged: bool
    segments: list[RoutedSegment]
    failed_nets: list[str]
    coarse: CoarseRouteResult
    hits: list[int] = field(default_factory=list)
    routed: list[int] = field(default_factory=list)
    stale_nets: list[str] = field(default_factory=list)
    keys: dict[int, str] = field(default_factory=dict)


def route_regions_eco(
    board: Any,
    mesh: CapacityMesh,
    region_nets: dict[str, list[int]],
    cache: RegionCache,
    *,
    boundaries: CoarseRouteResult | None = None,
    signal_layers: Sequence[str] | None = None,
    grid_step_mm: float | None = None,
    skip_nets: set[str] | tuple[str, ...] | frozenset[str] = (),
    region_hook=None,
    buses: dict | None = None,
) -> EcoResult:
    """Route each region from the cache when its inputs are unchanged, and with the region router when they aren't."""
    layers = list(signal_layers or getattr(board, "copper_layers", None) or ("F.Cu", "B.Cu"))
    skip = set(skip_nets)
    active = {n: r for n, r in region_nets.items() if n not in skip and not _GROUND_RE.match(n)}
    coarse = boundaries
    stale: list[str] = []
    if coarse is not None:
        stale = stale_nets(coarse, active)
    if coarse is None or stale:
        coarse = pathfinder_coarse_route(mesh, active, signal_layers=layers)
    res = EcoResult(converged=True, segments=[], failed_nets=[], coarse=coarse, stale_nets=stale)
    for rid in sorted(mesh.regions):
        region = mesh.regions[rid]
        terms, _ = region_terminals(region, board, coarse, skip)
        key = region_key(region, terms, layers, grid_step_mm, buses)
        res.keys[rid] = key
        oc = cache.get(key)
        if oc is not None:
            res.hits.append(rid)
        else:
            oc = route_single_region(region, board, coarse, signal_layers=layers, grid_step_mm=grid_step_mm,
                                     skip_nets=skip, region_hook=region_hook, buses=buses)
            res.routed.append(rid)
            cache.put(key, oc)
        res.segments += oc.segments
        res.failed_nets += [n for n in oc.failed_nets if n not in res.failed_nets]
        res.converged &= oc.ok
    res.converged &= coarse.converged
    return res
