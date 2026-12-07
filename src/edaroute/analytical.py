"""Analytical force-directed global pre-placer and Abacus/Tetris legalizer for mixed-signal boards."""
from __future__ import annotations

import itertools
import math

import numpy as np


def _box_center(box: tuple[float, float, float, float]) -> tuple[float, float]:
    return (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0


def _part_box_map(board) -> dict[str, tuple[float, float, float, float]]:
    return {p.ref: p.box() for p in board.parts}


def _net_weight(
    net: str,
    rf_nets: set[str],
    hsi_nets: set[str],
    power_nets: set[str],
    degree: int,
) -> float:
    if net.upper() == "GND" or degree < 2 or degree > 32:
        return 0.0
    if net in rf_nets:
        return 4.0
    if net in hsi_nets:
        return 3.0
    if net in power_nets:
        return 2.0
    return 1.0


def _point_to_seg_vec(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> tuple[float, np.ndarray]:
    ab = b - a
    len2 = float(ab[0] * ab[0] + ab[1] * ab[1])
    if len2 < 1e-8:
        d = p - a
        return float(math.hypot(d[0], d[1])), d
    t = max(0.0, min(1.0, float(np.dot(p - a, ab)) / len2))
    proj = a + t * ab
    d = p - proj
    return float(math.hypot(d[0], d[1])), d


def quadratic_global_place(
    board,
    fixed_refs: set[str],
    guidelines=None,
    rf_nets: set[str] | None = None,
    hsi_pairs: list[dict] | None = None,
    power_rails: list[dict] | None = None,
    iterations: int = 60,
    lr: float = 0.25,
    chains: list | None = None,
    critic_weights: dict[str, float] | None = None,
) -> dict[str, tuple[float, float]]:
    """Compute continuum equilibrium (x, y) courtyard centres minimizing weighted HPWL, smooth density, and critic terms."""
    boxes = _part_box_map(board)
    refs = list(boxes)
    if not refs:
        return {}
    ref_idx = {r: i for i, r in enumerate(refs)}
    n = len(refs)

    pos = np.array([_box_center(boxes[r]) for r in refs], dtype=float)
    sizes = np.array([[max(0.4, boxes[r][2] - boxes[r][0]), max(0.4, boxes[r][3] - boxes[r][1])] for r in refs], dtype=float)
    areas = sizes[:, 0] * sizes[:, 1]
    sides = {p.ref: p.side for p in board.parts}

    if board.outline is not None:
        ox0, oy0, ox1, oy1 = board.outline
    else:
        xs = [boxes[r][0] for r in refs] + [boxes[r][2] for r in refs]
        ys = [boxes[r][1] for r in refs] + [boxes[r][3] for r in refs]
        ox0, oy0, ox1, oy1 = min(xs) - 2.0, min(ys) - 2.0, max(xs) + 2.0, max(ys) + 2.0
    span_x = max(ox1 - ox0, 4.0)
    span_y = max(oy1 - oy0, 4.0)

    rf_set = set(rf_nets or ())
    if chains:
        rf_set.update(str(c[0]) for c in chains)
    hsi_set = {str(p[k]) for p in (hsi_pairs or (getattr(guidelines, "hsi_pairs", ()) if guidelines else ())) for k in ("pos", "neg") if k in p}
    pwr_set = {str(r["net"]) for r in (power_rails or (getattr(guidelines, "power_rails", ()) if guidelines else ())) if r.get("net")}
    moats = list(getattr(guidelines, "moat_barriers", ()) if guidelines else ())

    cw = {"rf_align": 1.5, "rf_corridor": 2.2, "escape_halo": 1.2, "rudy_overflow": 1.4}
    if critic_weights:
        cw.update({k: float(v) for k, v in critic_weights.items()})

    # Build sparse netlist star-clique pin offsets & weights.
    net_edges: list[tuple[int, int, float]] = []
    net_part_sets: dict[str, list[int]] = {}
    rf_hop_pairs: list[tuple[int, int]] = []
    for net, members in board.nets.items():
        part_refs = sorted({r for r, _ in members if r in ref_idx})
        if len(part_refs) >= 2 and net.upper() != "GND":
            net_part_sets[net] = [ref_idx[r] for r in part_refs]
        w = _net_weight(net, rf_set, hsi_set, pwr_set, len(part_refs))
        if w <= 0.0:
            continue
        k = len(part_refs)
        edge_w = w / max(1, k - 1)
        for i in range(k):
            ia = ref_idx[part_refs[i]]
            for j in range(i + 1, k):
                net_edges.append((ia, ref_idx[part_refs[j]], edge_w))

    # Build RF ordered chain hops and bypass-coupled pairs.
    rf_part_indices: set[int] = set()
    chain_hops: list[tuple[int, int]] = []
    for item in chains or ():
        if len(item) >= 3:
            ra, rb = str(item[1][0]), str(item[2][0])
            if ra in ref_idx and rb in ref_idx and ra != rb:
                ia, ib = ref_idx[ra], ref_idx[rb]
                chain_hops.append((ia, ib))
                rf_part_indices.update((ia, ib))
    for net in rf_set:
        pts = net_part_sets.get(net, [])
        if len(pts) == 2:
            rf_hop_pairs.append((pts[0], pts[1]))
            rf_part_indices.update(pts)
        else:
            rf_part_indices.update(pts)
    all_rf_hops = list(dict.fromkeys(chain_hops + rf_hop_pairs))

    # Extra strong decoupling pull from 2-pin bypass caps to power/RF ICs sharing a non-GND net.
    part_by_ref = {p.ref: p for p in board.parts}
    coupled_cap_ic: set[tuple[int, int]] = set()
    multi_pin_ics = [i for i, r in enumerate(refs) if len(part_by_ref[r].pads) >= 8]
    for net, members in board.nets.items():
        if net.upper() == "GND":
            continue
        involved = sorted({r for r, _ in members if r in ref_idx})
        if 2 <= len(involved) <= 6:
            caps = [r for r in involved if r.startswith("C") and len(part_by_ref[r].pads) == 2]
            ics = [r for r in involved if r.startswith("U") and len(part_by_ref[r].pads) >= 4]
            for c_ref in caps:
                for u_ref in ics:
                    ia, ib = ref_idx[c_ref], ref_idx[u_ref]
                    net_edges.append((ia, ib, 2.5))
                    coupled_cap_ic.add((ia, ib))
                    coupled_cap_ic.add((ib, ia))

    fixed_mask = np.array([r in fixed_refs for r in refs], dtype=bool)
    anchor_pos = pos.copy()

    # Smooth 2D grid for ePlace-style density + RUDY congestion repulsion.
    nx = int(min(32, max(8, round(span_x / 2.5))))
    ny = int(min(32, max(8, round(span_y / 2.5))))
    dx_bin = span_x / nx
    dy_bin = span_y / ny
    bin_cap = dx_bin * dy_bin * 0.72
    rudy_cap = 2.0 / 0.4  # 2 routing layers at 0.4 mm pitch baseline

    for it in range(max(10, int(iterations))):
        forces = np.zeros_like(pos)
        # Attractive weighted Wirelength gradient
        for ia, ib, ew in net_edges:
            dxy = pos[ib] - pos[ia]
            forces[ia] += ew * dxy
            forces[ib] -= ew * dxy

        # RF chain axial collinearity pull along ordered hops
        if cw["rf_align"] > 0.0 and len(chain_hops) >= 2:
            for (ia, ib), (ic, id_) in itertools.pairwise(chain_hops):
                if ib == ic:
                    axis = pos[id_] - pos[ia]
                    norm = float(math.hypot(axis[0], axis[1]))
                    if norm > 1e-4:
                        u = axis / norm
                        mid = pos[ia] + float(np.dot(pos[ib] - pos[ia], u)) * u
                        perp = mid - pos[ib]
                        forces[ib] += cw["rf_align"] * perp
                axis_ab = pos[ib] - pos[ia]
                forces[ia] += 0.35 * cw["rf_align"] * axis_ab
                forces[ib] -= 0.35 * cw["rf_align"] * axis_ab

        # Cross-RF corridor repulsion: keep uncoupled non-RF parts clear of RF hop corridors
        if cw["rf_corridor"] > 0.0 and all_rf_hops:
            corridor_r = 1.6
            for ia, ib in all_rf_hops:
                a_xy, b_xy = pos[ia], pos[ib]
                for idx in range(n):
                    if idx in rf_part_indices or fixed_mask[idx]:
                        continue
                    dist, vec = _point_to_seg_vec(pos[idx], a_xy, b_xy)
                    if dist < corridor_r:
                        if dist > 1e-4:
                            push = (corridor_r - dist) * cw["rf_corridor"] * (vec / dist)
                        else:
                            push = np.array([0.0, corridor_r * cw["rf_corridor"] * (1.0 if idx % 2 else -1.0)])
                        forces[idx] += push

        # Dedicated-pin escape halo around large multi-pin ICs for uncoupled nearby passives
        if cw["escape_halo"] > 0.0 and multi_pin_ics:
            halo_r = 2.0
            for ic_idx in multi_pin_ics:
                for idx in range(n):
                    if idx == ic_idx or fixed_mask[idx] or (idx, ic_idx) in coupled_cap_ic:
                        continue
                    if sides.get(refs[idx], "top") != sides.get(refs[ic_idx], "top"):
                        continue
                    dxy = pos[idx] - pos[ic_idx]
                    d = float(math.hypot(dxy[0], dxy[1]))
                    if 1e-4 < d < halo_r + max(sizes[ic_idx]) * 0.5:
                        gap = halo_r + max(sizes[ic_idx]) * 0.5 - d
                        forces[idx] += (gap * cw["escape_halo"] * 0.4) * (dxy / d)

        # RUDY tile utilization overflow gradient repulsion
        if cw["rudy_overflow"] > 0.0 and net_part_sets:
            rudy_grid = np.zeros((nx, ny), dtype=float)
            for p_indices in net_part_sets.values():
                nxs = pos[p_indices, 0]
                nys = pos[p_indices, 1]
                xlo, xhi = float(nxs.min()), float(nxs.max())
                ylo, yhi = float(nys.min()), float(nys.max())
                bw = max(xhi - xlo, dx_bin * 0.5)
                bh = max(yhi - ylo, dy_bin * 0.5)
                dens = ((xhi - xlo) + (yhi - ylo)) / (bw * bh)
                g0 = int(np.clip((xlo - ox0) / dx_bin, 0, nx - 1))
                g1 = int(np.clip((xhi - ox0) / dx_bin, 0, nx - 1))
                h0 = int(np.clip((ylo - oy0) / dy_bin, 0, ny - 1))
                h1 = int(np.clip((yhi - oy0) / dy_bin, 0, ny - 1))
                rudy_grid[g0 : g1 + 1, h0 : h1 + 1] += dens / rudy_cap
            r_exc = np.maximum(0.0, rudy_grid - 1.0)
            if r_exc.any():
                gx_all = np.clip(((pos[:, 0] - ox0) / dx_bin).astype(int), 0, nx - 1)
                gy_all = np.clip(((pos[:, 1] - oy0) / dy_bin).astype(int), 0, ny - 1)
                for idx in range(n):
                    if fixed_mask[idx]:
                        continue
                    bx, by = int(gx_all[idx]), int(gy_all[idx])
                    grad_x = r_exc[max(0, bx - 1), by] - r_exc[min(nx - 1, bx + 1), by]
                    grad_y = r_exc[bx, max(0, by - 1)] - r_exc[bx, min(ny - 1, by + 1)]
                    forces[idx, 0] += cw["rudy_overflow"] * grad_x
                    forces[idx, 1] += cw["rudy_overflow"] * grad_y

        # Density-grid electrostatic repulsion ramped smoothly over iterations
        rep_scale = 0.25 + 1.25 * (it / max(iterations - 1, 1))
        for side_val in ("top", "bottom"):
            idxs = [i for i, r in enumerate(refs) if sides.get(r, "top") == side_val]
            if len(idxs) < 2:
                continue
            density = np.zeros((nx, ny), dtype=float)
            for i in idxs:
                gx = int(np.clip((pos[i, 0] - ox0) / dx_bin, 0, nx - 1))
                gy = int(np.clip((pos[i, 1] - oy0) / dy_bin, 0, ny - 1))
                density[gx, gy] += areas[i]
            excess = np.maximum(0.0, density - bin_cap)
            if excess.any():
                gx_arr = np.clip(((pos[idxs, 0] - ox0) / dx_bin).astype(int), 0, nx - 1)
                gy_arr = np.clip(((pos[idxs, 1] - oy0) / dy_bin).astype(int), 0, ny - 1)
                for local_k, i in enumerate(idxs):
                    bx, by = gx_arr[local_k], gy_arr[local_k]
                    grad_x = (excess[max(0, bx - 1), by] - excess[min(nx - 1, bx + 1), by]) / max(dx_bin, 0.5)
                    grad_y = (excess[bx, max(0, by - 1)] - excess[bx, min(ny - 1, by + 1)]) / max(dy_bin, 0.5)
                    forces[i, 0] += rep_scale * grad_x
                    forces[i, 1] += rep_scale * grad_y

        # Direct pairwise soft overlap separation so close parts never collapse to the same centroid
        for i in range(n):
            if fixed_mask[i]:
                continue
            si = sides.get(refs[i], "top")
            for j in range(i + 1, n):
                if si != sides.get(refs[j], "top"):
                    continue
                req_x = (sizes[i, 0] + sizes[j, 0]) * 0.5 + 0.25
                req_y = (sizes[i, 1] + sizes[j, 1]) * 0.5 + 0.25
                dxy = pos[i] - pos[j]
                if abs(dxy[0]) < req_x and abs(dxy[1]) < req_y:
                    pen_x = req_x - abs(dxy[0])
                    pen_y = req_y - abs(dxy[1])
                    if pen_x < pen_y:
                        push = math.copysign(pen_x * 0.6 * rep_scale, dxy[0] if abs(dxy[0]) > 1e-4 else (i - j))
                        forces[i, 0] += push
                        if not fixed_mask[j]:
                            forces[j, 0] -= push
                    else:
                        push = math.copysign(pen_y * 0.6 * rep_scale, dxy[1] if abs(dxy[1]) > 1e-4 else (i - j))
                        forces[i, 1] += push
                        if not fixed_mask[j]:
                            forces[j, 1] -= push

        step = lr * (0.98 ** it)
        pos[~fixed_mask] += np.clip(forces[~fixed_mask] * step, -1.5, 1.5)
        pos[fixed_mask] = anchor_pos[fixed_mask]

        # Project back inside board outline and outside disallowed isolation moats.
        for i, ref in enumerate(refs):
            if fixed_mask[i]:
                continue
            hx, hy = sizes[i, 0] * 0.5, sizes[i, 1] * 0.5
            pos[i, 0] = float(np.clip(pos[i, 0], ox0 + hx, ox1 - hx))
            pos[i, 1] = float(np.clip(pos[i, 1], oy0 + hy, oy1 - hy))
            for moat in moats:
                if moat.is_allowed(ref):
                    continue
                mx0, my0, mx1, my1 = moat.rect
                if (mx0 - hx < pos[i, 0] < mx1 + hx) and (my0 - hy < pos[i, 1] < my1 + hy):
                    d_left = abs(pos[i, 0] - (mx0 - hx))
                    d_right = abs((mx1 + hx) - pos[i, 0])
                    d_up = abs(pos[i, 1] - (my0 - hy))
                    d_down = abs((my1 + hy) - pos[i, 1])
                    m = min(d_left, d_right, d_up, d_down)
                    if m == d_left:
                        pos[i, 0] = mx0 - hx - 0.1
                    elif m == d_right:
                        pos[i, 0] = mx1 + hx + 0.1
                    elif m == d_up:
                        pos[i, 1] = my0 - hy - 0.1
                    else:
                        pos[i, 1] = my1 + hy + 0.1

    return {r: (round(float(pos[i, 0]), 3), round(float(pos[i, 1]), 3)) for i, r in enumerate(refs)}


def legalize_placement(
    board,
    target_xy: dict[str, tuple[float, float]],
    fixed_refs: set[str],
    guidelines=None,
    clearance_mm: float = 0.25,
    rf_nets: set[str] | None = None,
) -> dict[str, tuple[float, float, int]]:
    """Priority-ordered Abacus/Tetris legalizer snapping target centres to nearest overlap-, outline-, and moat-legal poses."""
    boxes = _part_box_map(board)
    sides = {p.ref: p.side for p in board.parts}
    sizes = {r: (b[2] - b[0], b[3] - b[1]) for r, b in boxes.items()}
    moats = list(getattr(guidelines, "moat_barriers", ()) if guidelines else ())
    rf_set = set(rf_nets or ())
    rf_parts = {r for net in rf_set for r, _ in board.nets.get(net, ())}

    if board.outline is not None:
        ox0, oy0, ox1, oy1 = board.outline
    else:
        ox0, oy0, ox1, oy1 = (-1e6, -1e6, 1e6, 1e6)

    placed_boxes: dict[str, tuple[float, float, float, float]] = {}
    for r in fixed_refs:
        if r in boxes:
            placed_boxes[r] = boxes[r]

    def legal_box(ref: str, cx: float, cy: float) -> tuple[bool, tuple[float, float, float, float]]:
        w, h = sizes[ref]
        hx, hy = w * 0.5, h * 0.5
        bx = (cx - hx, cy - hy, cx + hx, cy + hy)
        if bx[0] < ox0 - 1e-6 or bx[1] < oy0 - 1e-6 or bx[2] > ox1 + 1e-6 or bx[3] > oy1 + 1e-6:
            return False, bx
        for moat in moats:
            if not moat.is_allowed(ref):
                mx0, my0, mx1, my1 = moat.rect
                if not (bx[2] <= mx0 or bx[0] >= mx1 or bx[3] <= my0 or bx[1] >= my1):
                    return False, bx
        s_ref = sides.get(ref, "top")
        for or_ref, ob in placed_boxes.items():
            if sides.get(or_ref, "top") != s_ref:
                continue
            if not (bx[2] + clearance_mm <= ob[0] or bx[0] >= ob[2] + clearance_mm or bx[3] + clearance_mm <= ob[1] or bx[1] >= ob[3] + clearance_mm):
                return False, bx
        return True, bx

    # Legalize RF/ICs first so high-priority parts keep ideal continuous positions; passives adjust around them.
    part_deg = {p.ref: len(p.pads) for p in board.parts}
    movable = sorted(
        (r for r in boxes if r not in fixed_refs),
        key=lambda r: (0 if r in rf_parts else 1, -part_deg.get(r, 0), r),
    )

    state: dict[str, tuple[float, float, int]] = {}
    offsets = [(0.0, 0.0)]
    for ring in np.arange(0.3, 12.1, 0.3):
        r_f = float(ring)
        for k in range(16):
            ang = 2.0 * math.pi * k / 16.0
            offsets.append((round(r_f * math.cos(ang), 3), round(r_f * math.sin(ang), 3)))

    for r in movable:
        tx, ty = target_xy.get(r, _box_center(boxes[r]))
        chosen = None
        for dx, dy in offsets:
            ok, bx = legal_box(r, tx + dx, ty + dy)
            if ok:
                chosen = (round(tx + dx, 3), round(ty + dy, 3), 0)
                placed_boxes[r] = bx
                break
        if chosen is None:
            # Fallback to original coordinates if board is extremely dense around target
            orig_c = _box_center(boxes[r])
            chosen = (round(orig_c[0], 3), round(orig_c[1], 3), 0)
            placed_boxes[r] = boxes[r]
        state[r] = chosen
    return state
