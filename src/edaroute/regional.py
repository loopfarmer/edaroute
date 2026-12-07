"""Parallel per-region routing with closed-loop PathFinder price negotiation (Roadmap Step 5)."""
from __future__ import annotations

import heapq
import math
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from .coarse_route import CapacityMesh, CoarseRouteResult, pathfinder_coarse_route
from .partition import RegionBox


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
    grid_step_mm: float = 0.5,
) -> tuple[bool, list[RoutedSegment], list[str]]:
    """Built-in 2-layer grid A* regional router connecting terminal sets within `region`."""
    import itertools

    nx = max(2, round(region.width / grid_step_mm) + 1)
    ny = max(2, round(region.height / grid_step_mm) + 1)
    occupied: set[tuple[int, int, int]] = set()
    segments: list[RoutedSegment] = []
    failed: list[str] = []

    def to_cell(x: float, y: float) -> tuple[int, int]:
        ix = min(nx - 1, max(0, round((x - region.x0) / grid_step_mm)))
        iy = min(ny - 1, max(0, round((y - region.y0) / grid_step_mm)))
        return ix, iy

    def to_xy(ix: int, iy: int) -> tuple[float, float]:
        return round(region.x0 + ix * grid_step_mm, 4), round(region.y0 + iy * grid_step_mm, 4)

    for net in sorted(net_terminals):
        terms = net_terminals[net]
        if len(terms) < 2:
            continue
        net_ok = True
        for (ax, ay, al), (bx, by, bl) in itertools.pairwise(terms):
            s = (*to_cell(ax, ay), 0 if al == "F.Cu" else 1)
            g = (*to_cell(bx, by), 0 if bl == "F.Cu" else 1)
            if s[:2] == g[:2]:
                segments.append(RoutedSegment(net=net, x0=round(ax, 4), y0=round(ay, 4), x1=round(bx, 4), y1=round(by, 4), layer=al))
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
                nbrs = [
                    ((cx + dx, cy + dy, cl), math.hypot(dx, dy))
                    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
                    if 0 <= cx + dx < nx and 0 <= cy + dy < ny
                ]
                nbrs.append(((cx, cy, 1 - cl), 3.0))
                for nxt, step_c in nbrs:
                    if nxt != g and nxt in occupied:
                        continue
                    ng = gc + step_c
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
            for node in path[1:-1]:
                occupied.add(node)
            for u, v in itertools.pairwise(path):
                if u[:2] != v[:2]:
                    ux, uy = to_xy(u[0], u[1])
                    vx, vy = to_xy(v[0], v[1])
                    segments.append(RoutedSegment(net=net, x0=ux, y0=uy, x1=vx, y1=vy, layer="F.Cu" if u[2] == 0 else "B.Cu"))

        if not net_ok:
            failed.append(net)

    return len(failed) == 0, segments, failed


def route_single_region(
    region: RegionBox,
    board: Any,
    coarse_result: CoarseRouteResult,
    *,
    region_hook: Callable[[RegionBox, dict[str, list[tuple[float, float, str]]]], RegionOutcome] | None = None,
) -> RegionOutcome:
    """Route all net terminals falling inside `region` plus fixed boundary crossing pins."""
    ref_set = set(region.refs)
    net_terminals: dict[str, list[tuple[float, float, str]]] = {}
    slot_refs_by_net: dict[str, list[str]] = {}

    for part in board.parts:
        if part.ref not in ref_set:
            continue
        for pd in part.pads:
            if not pd.net or pd.net.upper() == "GND":
                continue
            lyr = "B.Cu" if part.side == "bottom" else "F.Cu"
            net_terminals.setdefault(pd.net, []).append((float(pd.x), float(pd.y), lyr))

    for net, clist in coarse_result.crossings.items():
        for cr in clist:
            if region.region_id in (cr.region_a, cr.region_b):
                net_terminals.setdefault(net, []).append((cr.x_mm, cr.y_mm, cr.layer))
                slot_refs_by_net.setdefault(net, []).append(cr.slot_id)

    if region_hook is not None:
        outcome = region_hook(region, net_terminals)
        if not outcome.ok and not outcome.blocked_slots:
            outcome.blocked_slots = sorted({sid for n in outcome.failed_nets for sid in slot_refs_by_net.get(n, ())})
        return outcome

    ok, segs, failed = _grid_route_region(region, net_terminals)
    blocked = sorted({sid for n in failed for sid in slot_refs_by_net.get(n, ())})
    return RegionOutcome(region_id=region.region_id, ok=ok, segments=segs, failed_nets=failed, blocked_slots=blocked)


def route_regions_parallel(
    board: Any,
    mesh: CapacityMesh,
    region_nets: dict[str, list[int]],
    *,
    rf_nets: set[str] | tuple[str, ...] = (),
    hsi_nets: set[str] | tuple[str, ...] = (),
    max_negotiation_rounds: int = 5,
    workers: int | None = None,
    region_hook: Callable[[RegionBox, dict[str, list[tuple[float, float, str]]]], RegionOutcome] | None = None,
) -> RegionalRouteResult:
    """Run Steps 4+5 in closed loop: coarse route -> parallel regions -> raise blocked slot prices."""
    regions = [mesh.regions[rid] for rid in sorted(mesh.regions)]
    rounds_run = 0
    latest_coarse = pathfinder_coarse_route(mesh, region_nets, rf_nets=rf_nets, hsi_nets=hsi_nets)
    outcomes: list[RegionOutcome] = []

    for rnd in range(1, max(1, int(max_negotiation_rounds)) + 1):
        rounds_run = rnd
        if rnd > 1:
            latest_coarse = pathfinder_coarse_route(mesh, region_nets, rf_nets=rf_nets, hsi_nets=hsi_nets)

        with ThreadPoolExecutor(max_workers=workers or min(8, max(1, len(regions)))) as ex:
            outcomes = list(
                ex.map(
                    lambda reg, cr=latest_coarse: route_single_region(reg, board, cr, region_hook=region_hook),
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
