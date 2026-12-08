"""PathFinder negotiated-congestion coarse routing over priced region boundaries (Roadmap Step 4)."""
from __future__ import annotations

import heapq
import itertools
import math
from dataclasses import dataclass, field

from .partition import RegionBox


@dataclass
class BoundarySlot:
    slot_id: str
    region_a: int
    region_b: int
    p0: tuple[float, float]
    p1: tuple[float, float]
    capacity: int
    base_cost: float
    history_cost: float = 0.0
    occupancy: int = 0

    @property
    def center(self) -> tuple[float, float]:
        return round((self.p0[0] + self.p1[0]) * 0.5, 4), round((self.p0[1] + self.p1[1]) * 0.5, 4)


@dataclass
class CapacityMesh:
    regions: dict[int, RegionBox]
    slots: dict[str, BoundarySlot] = field(default_factory=dict)
    adj: dict[int, list[tuple[int, str]]] = field(default_factory=dict)

    def penalize_slots(self, slot_ids: list[str] | set[str], delta: float = 2.0) -> None:
        """Increase PathFinder history penalty for slots that caused downstream regional failures."""
        for sid in slot_ids:
            if sid in self.slots:
                self.slots[sid].history_cost += float(delta)


@dataclass
class BoundaryCrossing:
    slot_id: str
    region_a: int
    region_b: int
    x_mm: float
    y_mm: float
    layer: str


@dataclass
class CoarseRouteResult:
    converged: bool
    iterations: int
    overflow: int
    net_paths: dict[str, list[int]]
    crossings: dict[str, list[BoundaryCrossing]]
    congested_slots: list[str]


def build_capacity_mesh(
    regions: list[RegionBox],
    *,
    layers: int = 2,
    track_pitch_mm: float = 0.4,
    slot_pitch_mm: float = 2.0,
) -> CapacityMesh:
    """Build discrete crossing slots along every shared boundary between adjacent `RegionBox` regions."""
    reg_map = {r.region_id: r for r in regions}
    slots: dict[str, BoundarySlot] = {}
    adj: dict[int, list[tuple[int, str]]] = {r.region_id: [] for r in regions}
    tol = 1e-3

    for i in range(len(regions)):
        a = regions[i]
        for j in range(i + 1, len(regions)):
            b = regions[j]
            shared: list[tuple[tuple[float, float], tuple[float, float]]] = []
            # Vertical shared boundary (a right == b left or a left == b right)
            if abs(a.x1 - b.x0) < tol or abs(b.x1 - a.x0) < tol:
                xv = a.x1 if abs(a.x1 - b.x0) < tol else a.x0
                y0, y1 = max(a.y0, b.y0), min(a.y1, b.y1)
                if y1 - y0 > 1e-3:
                    shared.append(((xv, y0), (xv, y1)))
            # Horizontal shared boundary
            if abs(a.y1 - b.y0) < tol or abs(b.y1 - a.y0) < tol:
                yv = a.y1 if abs(a.y1 - b.y0) < tol else a.y0
                x0, x1 = max(a.x0, b.x0), min(a.x1, b.x1)
                if x1 - x0 > 1e-3:
                    shared.append(((x0, yv), (x1, yv)))

            for (sx0, sy0), (sx1, sy1) in shared:
                seg_len = math.hypot(sx1 - sx0, sy1 - sy0)
                n_slots = max(1, round(seg_len / max(slot_pitch_mm, 0.5)))
                for s_idx in range(n_slots):
                    t0 = s_idx / n_slots
                    t1 = (s_idx + 1) / n_slots
                    p0 = (sx0 + (sx1 - sx0) * t0, sy0 + (sy1 - sy0) * t0)
                    p1 = (sx0 + (sx1 - sx0) * t1, sy0 + (sy1 - sy0) * t1)
                    sub_len = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                    cap = max(1, int(sub_len * layers / max(track_pitch_mm, 0.05)))
                    sid = f"S_{a.region_id}_{b.region_id}_{len(slots)}"
                    slot = BoundarySlot(
                        slot_id=sid,
                        region_a=a.region_id,
                        region_b=b.region_id,
                        p0=p0,
                        p1=p1,
                        capacity=cap,
                        base_cost=1.0,
                    )
                    slots[sid] = slot
                    adj[a.region_id].append((b.region_id, sid))
                    adj[b.region_id].append((a.region_id, sid))

    return CapacityMesh(regions=reg_map, slots=slots, adj=adj)


def _region_center(r: RegionBox) -> tuple[float, float]:
    return (r.x0 + r.x1) * 0.5, (r.y0 + r.y1) * 0.5


def _astar_region_path(
    mesh: CapacityMesh,
    start_reg: int,
    goal_reg: int,
    *,
    p_fac: float,
) -> tuple[list[int], list[str]]:
    if start_reg == goal_reg:
        return [start_reg], []
    gx, gy = _region_center(mesh.regions[goal_reg])
    pq: list[tuple[float, float, int, list[int], list[str]]] = [(0.0, 0.0, start_reg, [start_reg], [])]
    best_g: dict[int, float] = {start_reg: 0.0}

    while pq:
        _, g_cost, cur, rpath, spath = heapq.heappop(pq)
        if cur == goal_reg:
            return rpath, spath
        if g_cost > best_g.get(cur, float("inf")) + 1e-9:
            continue
        for nxt, sid in mesh.adj.get(cur, ()):
            slot = mesh.slots[sid]
            present = 1.0 + p_fac * max(0, slot.occupancy - slot.capacity + 1)
            spread = 0.05 * (slot.occupancy / max(slot.capacity, 1))
            step_cost = slot.base_cost * (1.0 + slot.history_cost) * present + spread
            ng = g_cost + step_cost
            if ng + 1e-9 < best_g.get(nxt, float("inf")):
                best_g[nxt] = ng
                nx, ny = _region_center(mesh.regions[nxt])
                h = 0.05 * math.hypot(gx - nx, gy - ny)
                heapq.heappush(pq, (ng + h, ng, nxt, rpath + [nxt], spath + [sid]))
    return [start_reg], []


def pathfinder_coarse_route(
    mesh: CapacityMesh,
    nets: dict[str, list[int]],
    *,
    rf_nets: set[str] | tuple[str, ...] = (),
    hsi_nets: set[str] | tuple[str, ...] = (),
    signal_layers: tuple[str, ...] | list[str] = ("F.Cu", "B.Cu"),
    max_iters: int = 30,
    h_fac: float = 0.5,
    p_fac_init: float = 0.5,
    p_fac_mult: float = 1.35,
) -> CoarseRouteResult:
    """Run McMurchie-Ebeling PathFinder negotiated-congestion routing on `CapacityMesh`."""
    rf_s = set(rf_nets)
    hsi_s = set(hsi_nets)

    def _net_prio(net: str) -> tuple[int, str]:
        if net in rf_s:
            return 0, net
        if net in hsi_s:
            return 1, net
        return 2, net

    ordered_nets = [n for n in sorted(nets, key=_net_prio) if len(dict.fromkeys(nets[n])) >= 2]
    net_slots: dict[str, list[str]] = {n: [] for n in ordered_nets}
    net_regions: dict[str, list[int]] = {n: [] for n in ordered_nets}

    p_fac = float(p_fac_init)
    converged = False
    iters_run = 0
    overflow = 0

    for it in range(1, max(1, int(max_iters)) + 1):
        iters_run = it
        for s in mesh.slots.values():
            s.occupancy = 0
        for n in ordered_nets:
            net_slots[n] = []
            net_regions[n] = []

            regs = list(dict.fromkeys(nets[n]))
            used_slots: list[str] = []
            full_reg_path = [regs[0]]
            for a, b in itertools.pairwise(regs):
                rp, sp = _astar_region_path(mesh, a, b, p_fac=p_fac)
                full_reg_path.extend(rp[1:])
                used_slots.extend(sp)
            # Deduplicate slots within the same net
            dedup_slots = list(dict.fromkeys(used_slots))
            for sid in dedup_slots:
                mesh.slots[sid].occupancy += 1
            net_slots[n] = dedup_slots
            net_regions[n] = full_reg_path

        overflow = sum(max(0, s.occupancy - s.capacity) for s in mesh.slots.values())
        if overflow == 0:
            converged = True
            break

        for s in mesh.slots.values():
            if s.occupancy > s.capacity:
                s.history_cost += float(h_fac) * (s.occupancy - s.capacity)
        p_fac *= float(p_fac_mult)

    # Materialize deterministic physical crossing coordinates along each boundary slot
    layers_seq = list(signal_layers) or ["F.Cu", "B.Cu"]
    slot_usage_cursor: dict[str, int] = {}
    crossings: dict[str, list[BoundaryCrossing]] = {}
    for n in ordered_nets:
        cl: list[BoundaryCrossing] = []
        for sid in net_slots[n]:
            slot = mesh.slots[sid]
            k = slot_usage_cursor.get(sid, 0)
            slot_usage_cursor[sid] = k + 1
            frac = (k + 1) / (max(slot.occupancy, 1) + 1)
            xm = round(slot.p0[0] + (slot.p1[0] - slot.p0[0]) * frac, 4)
            ym = round(slot.p0[1] + (slot.p1[1] - slot.p0[1]) * frac, 4)
            layer = layers_seq[0] if n in rf_s else layers_seq[k % len(layers_seq)]
            cl.append(BoundaryCrossing(slot_id=sid, region_a=slot.region_a, region_b=slot.region_b, x_mm=xm, y_mm=ym, layer=layer))
        if cl:
            crossings[n] = cl

    congested = sorted(sid for sid, s in mesh.slots.items() if s.occupancy > s.capacity)
    return CoarseRouteResult(
        converged=converged,
        iterations=iters_run,
        overflow=overflow,
        net_paths=net_regions,
        crossings=crossings,
        congested_slots=congested,
    )
