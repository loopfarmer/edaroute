"""Hypergraph cluster partitioning and guillotine region floorplanning (Roadmap Step 3)."""
from __future__ import annotations

import importlib.util
import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np


@dataclass
class Cluster:
    cluster_id: int
    refs: list[str]
    area_mm2: float
    rf_locked: bool = False


@dataclass
class PartitionResult:
    clusters: list[Cluster]
    assignment: dict[str, int]
    cut_edges: int
    backend: str
    supernodes: list[list[str]] = field(default_factory=list)


@dataclass
class RegionBox:
    region_id: int
    x0: float
    y0: float
    x1: float
    y1: float
    refs: list[str]

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)


def _part_area(part: Any) -> float:
    bx = part.box()
    return max(0.25, (bx[2] - bx[0]) * (bx[3] - bx[1]))


def _build_supernodes(board: Any, rf_chains: list | None) -> tuple[list[list[str]], set[int]]:
    """Coarsen RF chains and IC+bypass-cap pairs into atomic super-nodes."""
    all_refs = sorted(p.ref for p in board.parts)
    by_ref = {p.ref: p for p in board.parts}
    parent = {r: r for r in all_refs}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    rf_roots_raw: set[str] = set()
    for ch in rf_chains or ():
        if isinstance(ch, dict):
            pts = [str(ch.get("entry", "")).split(".")[0], str(ch.get("exit", "")).split(".")[0]]
        elif len(ch) >= 3:
            pts = [str(ch[1][0]), str(ch[2][0])]
        else:
            pts = []
        valid = [r for r in pts if r in by_ref]
        rf_roots_raw.update(valid)
        for r in valid[1:]:
            union(valid[0], r)

    # Bind 2-pin decoupling capacitors to their nearest attached multi-pin IC on non-GND nets
    for net, members in board.nets.items():
        if net.upper() == "GND":
            continue
        involved = sorted({r for r, _ in members if r in by_ref})
        if 2 <= len(involved) <= 6:
            caps = [r for r in involved if r.startswith("C") and len(by_ref[r].pads) == 2]
            ics = [r for r in involved if r.startswith("U") and len(by_ref[r].pads) >= 4]
            if ics:
                for c in caps:
                    cb = by_ref[c].box()
                    ccx, ccy = (cb[0] + cb[2]) * 0.5, (cb[1] + cb[3]) * 0.5
                    nearest = min(
                        ics,
                        key=lambda u: math.hypot(
                            (by_ref[u].box()[0] + by_ref[u].box()[2]) * 0.5 - ccx,
                            (by_ref[u].box()[1] + by_ref[u].box()[3]) * 0.5 - ccy,
                        ),
                    )
                    union(nearest, c)

    groups: dict[str, list[str]] = {}
    for r in all_refs:
        groups.setdefault(find(r), []).append(r)

    supernodes = [sorted(v) for v in sorted(groups.values(), key=lambda g: g[0])]
    rf_sn_idx = {i for i, sn in enumerate(supernodes) if any(r in rf_roots_raw for r in sn)}
    return supernodes, rf_sn_idx


def _hyperedge_list(board: Any, supernodes: list[list[str]]) -> list[tuple[list[int], float]]:
    ref_to_sn = {r: i for i, sn in enumerate(supernodes) for r in sn}
    edges: list[tuple[list[int], float]] = []
    for net, members in board.nets.items():
        if net.upper() == "GND":
            continue
        nodes = sorted({ref_to_sn[r] for r, _ in members if r in ref_to_sn})
        if 2 <= len(nodes) <= 24:
            w = 3.0 if net.upper().startswith(("RF", "CLK", "IN", "OUT")) else 1.0
            edges.append((nodes, w))
    return edges


def _cut_count(edges: list[tuple[list[int], float]], labels: list[int]) -> int:
    cuts = 0
    for nodes, _ in edges:
        if len({labels[u] for u in nodes}) > 1:
            cuts += 1
    return cuts


def _spectral_bisect_fm(
    indices: list[int],
    weights: list[float],
    edges: list[tuple[list[int], float]],
    target_k: int,
) -> dict[int, int]:
    """Deterministic spectral Fiedler bisection + FM boundary swap pass, recursively split to target_k."""
    if len(indices) <= 1 or target_k <= 1:
        return {u: 0 for u in indices}

    pos = {u: k for k, u in enumerate(indices)}
    m = len(indices)
    adj = np.zeros((m, m), dtype=float)
    for nodes, w in edges:
        sub = [pos[u] for u in nodes if u in pos]
        if len(sub) < 2:
            continue
        cw = w / (len(sub) - 1)
        for i in range(len(sub)):
            for j in range(i + 1, len(sub)):
                a, b = sub[i], sub[j]
                adj[a, b] += cw
                adj[b, a] += cw

    deg = adj.sum(axis=1)
    lap = np.diag(deg) - adj
    if np.any(adj > 0):
        _, vecs = np.linalg.eigh(lap)
        fiedler = vecs[:, 1] if vecs.shape[1] > 1 else vecs[:, 0]
        order = sorted(range(m), key=lambda i: (float(fiedler[i]), indices[i]))
    else:
        order = list(range(m))

    # Balance split by total supernode area around area / 2
    left_frac = (target_k // 2) / target_k
    total_w = sum(weights[u] for u in indices)
    target_left = total_w * left_frac
    part: dict[int, int] = {}
    acc = 0.0
    for idx_in_m in order:
        u = indices[idx_in_m]
        side = 0 if acc < target_left or len(part) == 0 else 1
        if len(part) == m - 1 and 1 not in part.values():
            side = 1
        part[u] = side
        if side == 0:
            acc += weights[u]

    # Single Fiduccia-Mattheyses gain sweep to reduce hyperedge cuts within ±25% area balance
    local_edges = [([u for u in nodes if u in pos], w) for nodes, w in edges]
    max_side_w = total_w * max(left_frac, 1.0 - left_frac) * 1.25 + 1.0
    w0 = sum(weights[u] for u in indices if part[u] == 0)
    w1 = total_w - w0
    for _ in range(3):
        moved = False
        for u in indices:
            cur = part[u]
            nxt = 1 - cur
            if (nxt == 0 and w0 + weights[u] > max_side_w) or (nxt == 1 and w1 + weights[u] > max_side_w):
                continue
            before_c = sum(w for nodes, w in local_edges if u in nodes and len({part[x] for x in nodes}) > 1)
            part[u] = nxt
            after_c = sum(w for nodes, w in local_edges if u in nodes and len({part[x] for x in nodes}) > 1)
            if after_c < before_c - 1e-6:
                if nxt == 0:
                    w0 += weights[u]
                    w1 -= weights[u]
                else:
                    w1 += weights[u]
                    w0 -= weights[u]
                moved = True
            else:
                part[u] = cur
        if not moved:
            break

    left_nodes = [u for u in indices if part[u] == 0]
    right_nodes = [u for u in indices if part[u] == 1]
    k_left = max(1, target_k // 2)
    k_right = max(1, target_k - k_left)
    out: dict[int, int] = {}
    if left_nodes:
        sub_l = _spectral_bisect_fm(left_nodes, weights, edges, k_left)
        for u, cid in sub_l.items():
            out[u] = cid
    offset = max(out.values(), default=-1) + 1
    if right_nodes:
        sub_r = _spectral_bisect_fm(right_nodes, weights, edges, k_right)
        for u, cid in sub_r.items():
            out[u] = offset + cid
    return out


def partition_netlist(
    board: Any,
    k_clusters: int = 4,
    *,
    rf_chains: list | None = None,
    prefer_kahypar: bool = True,
) -> PartitionResult:
    """Partition board parts into `k_clusters` keeping RF chains and coupled bypass caps atomic."""
    by_ref = {p.ref: p for p in board.parts}
    supernodes, rf_sn_idx = _build_supernodes(board, rf_chains)
    if not supernodes:
        return PartitionResult(clusters=[], assignment={}, cut_edges=0, backend="empty")

    k = max(1, min(int(k_clusters), len(supernodes)))
    sn_weights = [sum(_part_area(by_ref[r]) for r in sn) for sn in supernodes]
    edges = _hyperedge_list(board, supernodes)

    backend = "spectral_fm"
    sn_labels: dict[int, int] | None = None
    if prefer_kahypar and importlib.util.find_spec("kahypar") is not None and len(supernodes) > k > 1:
        try:
            import kahypar  # type: ignore

            eptr = [0]
            eind: list[int] = []
            for nodes, _ in edges:
                eind.extend(nodes)
                eptr.append(len(eind))
            hg = kahypar.Hypergraph(len(supernodes), len(edges), eptr, eind, k)
            ctx = kahypar.Context()
            ctx.setK(k)
            ctx.setEpsilon(0.15)
            kahypar.partition(hg, ctx)
            sn_labels = {i: int(hg.blockID(i)) for i in range(len(supernodes))}
            backend = "kahypar"
        except (ImportError, RuntimeError, ValueError):
            sn_labels = None

    if sn_labels is None:
        sn_labels = _spectral_bisect_fm(list(range(len(supernodes))), sn_weights, edges, k)

    # Renumber contiguous cluster IDs 0..M-1
    uniq = sorted(set(sn_labels.values()))
    remap = {old: new for new, old in enumerate(uniq)}
    lbl_list = [remap[sn_labels[i]] for i in range(len(supernodes))]

    clusters_map: dict[int, list[int]] = {}
    for sn_i, cid in enumerate(lbl_list):
        clusters_map.setdefault(cid, []).append(sn_i)

    clusters: list[Cluster] = []
    assignment: dict[str, int] = {}
    for cid in sorted(clusters_map):
        sn_idxs = clusters_map[cid]
        refs = sorted(r for i in sn_idxs for r in supernodes[i])
        area = round(sum(sn_weights[i] for i in sn_idxs), 3)
        clusters.append(Cluster(cluster_id=cid, refs=refs, area_mm2=area, rf_locked=any(i in rf_sn_idx for i in sn_idxs)))
        for r in refs:
            assignment[r] = cid

    return PartitionResult(
        clusters=clusters,
        assignment=assignment,
        cut_edges=_cut_count(edges, lbl_list),
        backend=backend,
        supernodes=supernodes,
    )


def _guillotine_split(
    clusters: list[Cluster],
    rect: tuple[float, float, float, float],
    anchors: dict[int, tuple[float, float]],
) -> list[RegionBox]:
    x0, y0, x1, y1 = rect
    if not clusters:
        return []
    if len(clusters) == 1:
        c = clusters[0]
        return [RegionBox(region_id=c.cluster_id, x0=round(x0, 4), y0=round(y0, 4), x1=round(x1, 4), y1=round(y1, 4), refs=list(c.refs))]

    w, h = x1 - x0, y1 - y0
    split_x = w >= h
    ordered = sorted(
        clusters,
        key=lambda c: (anchors.get(c.cluster_id, ((x0 + x1) * 0.5, (y0 + y1) * 0.5))[0 if split_x else 1], c.cluster_id),
    )
    tot_a = sum(max(0.1, c.area_mm2) for c in ordered)
    half_a = 0.0
    split_idx = 1
    best_diff = float("inf")
    for idx in range(1, len(ordered)):
        half_a += max(0.1, ordered[idx - 1].area_mm2)
        diff = abs(half_a - tot_a * 0.5)
        if diff < best_diff:
            best_diff = diff
            split_idx = idx
    left_c, right_c = ordered[:split_idx], ordered[split_idx:]
    frac = min(0.8, max(0.2, sum(max(0.1, c.area_mm2) for c in left_c) / max(tot_a, 1e-6)))
    if split_x:
        xm = x0 + w * frac
        return _guillotine_split(left_c, (x0, y0, xm, y1), anchors) + _guillotine_split(right_c, (xm, y0, x1, y1), anchors)
    ym = y0 + h * frac
    return _guillotine_split(left_c, (x0, y0, x1, ym), anchors) + _guillotine_split(right_c, (x0, ym, x1, y1), anchors)


def floorplan_clusters(
    partition: PartitionResult,
    outline_rect: tuple[float, float, float, float],
    fixed_positions: dict[str, tuple[float, float]] | None = None,
) -> list[RegionBox]:
    """Slice `outline_rect` into non-overlapping area-balanced `RegionBox` zones per cluster."""
    anchors: dict[int, tuple[float, float]] = {}
    if fixed_positions:
        for c in partition.clusters:
            pts = [fixed_positions[r] for r in c.refs if r in fixed_positions]
            if pts:
                anchors[c.cluster_id] = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    regions = _guillotine_split(partition.clusters, outline_rect, anchors)
    return sorted(regions, key=lambda r: r.region_id)


def partition_spatial(
    board: Any,
    outline_rect: tuple[float, float, float, float],
    k_clusters: int = 4,
) -> tuple[PartitionResult, list[RegionBox]]:
    """KD-bisect placed components directly inside `outline_rect` so parts stay within their RegionBox."""
    pos = {pt.ref: ((pt.box()[0] + pt.box()[2]) * 0.5, (pt.box()[1] + pt.box()[3]) * 0.5) for pt in board.parts}
    if not pos:
        return PartitionResult(clusters=[], assignment={}, cut_edges=0, backend="empty"), []

    areas = {pt.ref: _part_area(pt) for pt in board.parts}
    all_refs = sorted(pos)
    k = max(1, min(int(k_clusters), len(all_refs)))

    def _split(rlist: list[str], rect: tuple[float, float, float, float], kk: int, cid_start: int) -> list[RegionBox]:
        x0, y0, x1, y1 = rect
        if kk <= 1 or len(rlist) <= 1:
            return [
                RegionBox(
                    region_id=cid_start,
                    x0=round(x0, 4),
                    y0=round(y0, 4),
                    x1=round(x1, 4),
                    y1=round(y1, 4),
                    refs=sorted(rlist),
                )
            ]
        w, h = x1 - x0, y1 - y0
        split_x = w >= h
        ordered = sorted(rlist, key=lambda r: (pos[r][0 if split_x else 1], r))
        k_l = max(1, kk // 2)
        k_r = kk - k_l
        mid_i = max(1, min(len(ordered) - 1, round(len(ordered) * k_l / kk)))
        left_r, right_r = ordered[:mid_i], ordered[mid_i:]
        if split_x:
            xm = 0.5 * (pos[left_r[-1]][0] + pos[right_r[0]][0])
            xm = min(x1 - 0.1 * w, max(x0 + 0.1 * w, xm))
            return _split(left_r, (x0, y0, xm, y1), k_l, cid_start) + _split(right_r, (xm, y0, x1, y1), k_r, cid_start + k_l)
        ym = 0.5 * (pos[left_r[-1]][1] + pos[right_r[0]][1])
        ym = min(y1 - 0.1 * h, max(y0 + 0.1 * h, ym))
        return _split(left_r, (x0, y0, x1, ym), k_l, cid_start) + _split(right_r, (x0, ym, x1, y1), k_r, cid_start + k_l)

    regions = sorted(_split(all_refs, outline_rect, k, 0), key=lambda r: r.region_id)
    clusters: list[Cluster] = []
    assignment: dict[str, int] = {}
    for reg in regions:
        area = round(sum(areas[r] for r in reg.refs), 3)
        clusters.append(Cluster(cluster_id=reg.region_id, refs=list(reg.refs), area_mm2=area))
        for r in reg.refs:
            assignment[r] = reg.region_id

    edges = _hyperedge_list(board, [[r] for r in all_refs])
    labels = [assignment[r] for r in all_refs]
    cuts = _cut_count(edges, labels)
    return (
        PartitionResult(clusters=clusters, assignment=assignment, cut_edges=cuts, backend="spatial_kd"),
        regions,
    )
