"""Parallel per-region routing with closed-loop PathFinder price negotiation (Roadmap Step 5)."""
from __future__ import annotations

import heapq
import itertools
import math
import re
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from .coarse_route import CapacityMesh, CoarseRouteResult, pathfinder_coarse_route
from .partition import RegionBox

_GROUND_RE = re.compile(r"^(A?GND|DGND|PGND|CGND|AGND\d*|DGND\d*)$", re.IGNORECASE)
_POWER_RE = re.compile(
    r"^(P\d+V\d*|V\d+P\d*|V\d+_|A?VDD|D?VDD|IOVDD|PVDD|A?VCC|D?VCC|VCC|VDD|VBAT|12V|5V|3V3|VBUS|VADJ)",
    re.IGNORECASE,
)


def is_power_net(net: str, zone_nets: set[str] | frozenset[str] = frozenset(), pin_count: int = 0) -> bool:
    """Return True for ground, zone-poured planes, and multi-pin power distribution rails."""
    if not net:
        return True
    if _GROUND_RE.match(net) or net in zone_nets:
        return True
    return bool(pin_count >= 3 and _POWER_RE.match(net))


def _mst_edges(terms: list[tuple[float, float, str]]) -> list[tuple[tuple[float, float, str], tuple[float, float, str]]]:
    """Order terminals along a Euclidean Minimum Spanning Tree so multi-pin nets avoid artificial zigzags."""
    if len(terms) < 2:
        return []
    # Deduplicate identical physical points while preserving distinct layers/coords
    uniq = list(dict.fromkeys(terms))
    if len(uniq) < 2:
        return []
    inside = {0}
    out = set(range(1, len(uniq)))
    edges: list[tuple[tuple[float, float, str], tuple[float, float, str]]] = []
    while out:
        best_d = math.inf
        best_i, best_j = 0, next(iter(out))
        for i in inside:
            ax, ay, _ = uniq[i]
            for j in out:
                bx, by, _ = uniq[j]
                d = math.hypot(bx - ax, by - ay)
                if d < best_d:
                    best_d, best_i, best_j = d, i, j
        edges.append((uniq[best_i], uniq[best_j]))
        inside.add(best_j)
        out.remove(best_j)
    return edges


@dataclass
class RoutedSegment:
    net: str
    x0: float
    y0: float
    x1: float
    y1: float
    layer: str


@dataclass
class RegionOutcome:
    region_id: int
    ok: bool
    segments: list[RoutedSegment] = field(default_factory=list)
    failed_nets: list[str] = field(default_factory=list)
    blocked_slots: list[str] = field(default_factory=list)


@dataclass
class RegionalRouteResult:
    converged: bool
    rounds: int
    region_outcomes: list[RegionOutcome]
    segments: list[RoutedSegment]
    failed_nets: list[str]
    coarse: CoarseRouteResult


def _grid_route_region(
    region: RegionBox,
    net_terminals: dict[str, list[tuple[float, float, str]]],
    *,
    grid_step_mm: float | None = None,
    signal_layers: Sequence[str] = ("F.Cu", "B.Cu"),
) -> tuple[bool, list[RoutedSegment], list[str]]:
    """Built-in multi-layer MST grid A* regional router connecting terminal sets within `region`."""
    layers = list(signal_layers) or ["F.Cu", "B.Cu"]
    n_layers = max(2, len(layers))
    layer_idx = {lyr: i for i, lyr in enumerate(layers)}

    all_pts = [(x, y) for pts in net_terminals.values() for x, y, _ in pts]
    gx0, gy0, gx1, gy1 = region.x0, region.y0, region.x1, region.y1
    if all_pts:
        min_px = min(x for x, _ in all_pts)
        max_px = max(x for x, _ in all_pts)
        min_py = min(y for _, y in all_pts)
        max_py = max(y for _, y in all_pts)
        if min_px < gx0:
            gx0 = min_px - 1.0
        if max_px > gx1:
            gx1 = max_px + 1.0
        if min_py < gy0:
            gy0 = min_py - 1.0
        if max_py > gy1:
            gy1 = max_py + 1.0
    gw = max(0.5, gx1 - gx0)
    gh = max(0.5, gy1 - gy0)

    if grid_step_mm is None:
        step_mm = 0.5
        min_d = math.inf
        for i in range(min(len(all_pts), 80)):
            ax, ay = all_pts[i]
            for j in range(i + 1, min(len(all_pts), 80)):
                d = math.hypot(all_pts[j][0] - ax, all_pts[j][1] - ay)
                if d > 1e-4 and d < min_d:
                    min_d = d
        if min_d < 0.7:
            fine_cells = (round(gw / 0.25) + 1) * (round(gh / 0.25) + 1) * n_layers
            if fine_cells <= 250_000:
                step_mm = 0.25
    else:
        step_mm = max(0.1, float(grid_step_mm))

    nx = max(2, round(gw / step_mm) + 1)
    ny = max(2, round(gh / step_mm) + 1)
    occupied: set[tuple[int, int, int]] = set()
    segments: list[RoutedSegment] = []
    failed: list[str] = []

    def to_cell(x: float, y: float) -> tuple[int, int]:
        ix = min(nx - 1, max(0, round((x - gx0) / step_mm)))
        iy = min(ny - 1, max(0, round((y - gy0) / step_mm)))
        return ix, iy

    def to_xy(ix: int, iy: int) -> tuple[float, float]:
        return round(gx0 + ix * step_mm, 4), round(gy0 + iy * step_mm, 4)

    def _layer_id(name: str) -> int:
        if name in layer_idx:
            return layer_idx[name]
        return len(layers) - 1 if name == "B.Cu" else 0

    for net in sorted(net_terminals):
        terms = net_terminals[net]
        edges = _mst_edges(terms)
        if not edges:
            continue
        net_ok = True
        net_segs: list[RoutedSegment] = []
        net_cells: set[tuple[int, int, int]] = set()
        net_term_cells = {(*to_cell(x, y), _layer_id(l)) for x, y, l in terms}

        for (ax, ay, al), (bx, by, bl) in edges:
            s = (*to_cell(ax, ay), _layer_id(al))
            g = (*to_cell(bx, by), _layer_id(bl))
            if s[:2] == g[:2]:
                net_segs.append(RoutedSegment(net=net, x0=round(ax, 4), y0=round(ay, 4), x1=round(bx, 4), y1=round(by, 4), layer=al))
                continue

            pq: list[tuple[float, float, tuple[int, int, int]]] = [(0.0, 0.0, s)]
            best: dict[tuple[int, int, int], float] = {s: 0.0}
            prev: dict[tuple[int, int, int], tuple[int, int, int]] = {}
            found = False

            while pq:
                _, gc, cur = heapq.heappop(pq)
                if cur == g:
                    found = True
                    break
                if gc > best.get(cur, float("inf")) + 1e-9:
                    continue
                cx, cy, cl = cur
                nbrs: list[tuple[tuple[int, int, int], float]] = [
                    ((cx + dx, cy + dy, cl), 1.0)
                    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
                    if 0 <= cx + dx < nx and 0 <= cy + dy < ny
                ]
                for nl in range(n_layers):
                    if nl != cl:
                        nbrs.append(((cx, cy, nl), 3.0))
                for nxt, step_c in nbrs:
                    if nxt != g and nxt not in net_term_cells and nxt in occupied:
                        continue
                    ng = gc + (0.2 if nxt in net_cells else step_c)
                    if ng + 1e-9 < best.get(nxt, float("inf")):
                        best[nxt] = ng
                        prev[nxt] = cur
                        h = abs(nxt[0] - g[0]) + abs(nxt[1] - g[1])
                        heapq.heappush(pq, (ng + h, ng, nxt))

            if not found:
                net_ok = False
                break

            path: list[tuple[int, int, int]] = [g]
            cur = g
            while cur in prev:
                cur = prev[cur]
                path.append(cur)
            path.reverse()
            net_cells.update(path[1:-1])
            for u, v in itertools.pairwise(path):
                if u[:2] != v[:2]:
                    ux, uy = to_xy(u[0], u[1])
                    vx, vy = to_xy(v[0], v[1])
                    lname = layers[u[2]] if u[2] < len(layers) else "B.Cu"
                    net_segs.append(RoutedSegment(net=net, x0=ux, y0=uy, x1=vx, y1=vy, layer=lname))

        if net_ok:
            occupied.update(net_cells)
            segments.extend(net_segs)
        else:
            failed.append(net)

    return len(failed) == 0, segments, failed


def route_single_region(
    region: RegionBox,
    board: Any,
    coarse_result: CoarseRouteResult,
    *,
    signal_layers: Sequence[str] = ("F.Cu", "B.Cu"),
    grid_step_mm: float | None = None,
    skip_nets: set[str] | tuple[str, ...] | frozenset[str] = (),
    region_hook: Callable[[RegionBox, dict[str, list[tuple[float, float, str]]]], RegionOutcome] | None = None,
) -> RegionOutcome:
    """Route all net terminals falling inside `region` plus fixed boundary crossing pins."""
    ref_set = set(region.refs)
    skip = set(skip_nets)
    net_terminals: dict[str, list[tuple[float, float, str]]] = {}
    slot_refs_by_net: dict[str, list[str]] = {}

    for part in board.parts:
        if part.ref not in ref_set:
            continue
        for pd in part.pads:
            if not pd.net or _GROUND_RE.match(pd.net) or pd.net in skip:
                continue
            lyr = "B.Cu" if part.side == "bottom" else "F.Cu"
            net_terminals.setdefault(pd.net, []).append((float(pd.x), float(pd.y), lyr))

    for net, clist in coarse_result.crossings.items():
        if net in skip:
            continue
        for cr in clist:
            if region.region_id in (cr.region_a, cr.region_b):
                net_terminals.setdefault(net, []).append((cr.x_mm, cr.y_mm, cr.layer))
                slot_refs_by_net.setdefault(net, []).append(cr.slot_id)

    if region_hook is not None:
        outcome = region_hook(region, net_terminals)
        if not outcome.ok and not outcome.blocked_slots:
            outcome.blocked_slots = sorted({sid for n in outcome.failed_nets for sid in slot_refs_by_net.get(n, ())})
        return outcome

    ok, segs, failed = _grid_route_region(region, net_terminals, grid_step_mm=grid_step_mm, signal_layers=signal_layers)
    blocked = sorted({sid for n in failed for sid in slot_refs_by_net.get(n, ())})
    return RegionOutcome(region_id=region.region_id, ok=ok, segments=segs, failed_nets=failed, blocked_slots=blocked)


def route_regions_parallel(
    board: Any,
    mesh: CapacityMesh,
    region_nets: dict[str, list[int]],
    *,
    rf_nets: set[str] | tuple[str, ...] = (),
    hsi_nets: set[str] | tuple[str, ...] = (),
    signal_layers: Sequence[str] | None = None,
    grid_step_mm: float | None = None,
    skip_nets: set[str] | tuple[str, ...] | frozenset[str] = (),
    max_negotiation_rounds: int = 5,
    workers: int | None = None,
    region_hook: Callable[[RegionBox, dict[str, list[tuple[float, float, str]]]], RegionOutcome] | None = None,
) -> RegionalRouteResult:
    """Run Steps 4+5 in closed loop: coarse route -> parallel regions -> raise blocked slot prices."""
    layers = list(signal_layers or getattr(board, "copper_layers", None) or ("F.Cu", "B.Cu"))
    skip = set(skip_nets)
    active_nets = {n: regs for n, regs in region_nets.items() if n not in skip and not _GROUND_RE.match(n)}
    regions = [mesh.regions[rid] for rid in sorted(mesh.regions)]
    rounds_run = 0
    latest_coarse = pathfinder_coarse_route(mesh, active_nets, rf_nets=rf_nets, hsi_nets=hsi_nets, signal_layers=layers)
    outcomes: list[RegionOutcome] = []

    for rnd in range(1, max(1, int(max_negotiation_rounds)) + 1):
        rounds_run = rnd
        if rnd > 1:
            latest_coarse = pathfinder_coarse_route(mesh, active_nets, rf_nets=rf_nets, hsi_nets=hsi_nets, signal_layers=layers)

        with ThreadPoolExecutor(max_workers=workers or min(8, max(1, len(regions)))) as ex:
            outcomes = list(
                ex.map(
                    lambda reg, cr=latest_coarse: route_single_region(
                        reg, board, cr, signal_layers=layers, grid_step_mm=grid_step_mm, skip_nets=skip, region_hook=region_hook,
                    ),
                    regions,
                )
            )

        blocked_all = sorted({sid for oc in outcomes if not oc.ok for sid in oc.blocked_slots})
        if all(oc.ok for oc in outcomes) and latest_coarse.converged:
            break
        if blocked_all:
            mesh.penalize_slots(blocked_all, delta=2.5)
        elif not latest_coarse.congested_slots:
            break

    all_segs = [seg for oc in outcomes for seg in oc.segments]
    failed_all = sorted({fn for oc in outcomes for fn in oc.failed_nets})
    return RegionalRouteResult(
        converged=all(oc.ok for oc in outcomes) and latest_coarse.converged,
        rounds=rounds_run,
        region_outcomes=outcomes,
        segments=all_segs,
        failed_nets=failed_all,
        coarse=latest_coarse,
    )
