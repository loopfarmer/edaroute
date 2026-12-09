"""Refine a placed KiCad board by local moves, each kept only if edaloop's placement critic scores it better.

The critic's findings are about exact pad geometry: an RF hop's path round other pads, an IC pin's escape, the order of
a row of capacitors. Global placement works at a coarser scale, and legalization moves parts further than that, so its
terms for them didn't help (docs/kicad-export.md). Here the critic itself judges every move, on the board as KiCad has it.

A pass takes the parts the critic's findings name, most costly first. For each it tries:
- nudges of 0.25, 0.5, 1 and 2 mm along each axis;
- quarter, half and three-quarter turns about the part's centre;
- swaps with nearby parts of the same footprint.
A move is legal when the part's courtyard box stays inside the board outline and overlaps no other part's on its side,
or no more of them than it did before. The legal moves are scored in parallel, and the best is kept if it lowers the
critic's cost. Passes repeat until one keeps nothing, or the time budget runs out.

Needs edaloop (its placement critic, `edaloop.placement`): installed (the `refine` extra), on PYTHONPATH, or named with
`--edaloop PATH`. `use_edaloop` checks it before any work starts.
"""
from __future__ import annotations

import math
import multiprocessing as mp
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import analytical, importer, kicad
from . import guidelines as guidelines_mod

NUDGES = [(s * d, 0) for d in (0.25, 0.5, 1.0, 2.0) for s in (1, -1)] + [(0, s * d) for d in (0.25, 0.5, 1.0, 2.0) for s in (1, -1)]
GROUP_NUDGES = [(s * d, 0) for d in (0.5, 1.0, 2.0) for s in (1, -1)] + [(0, s * d) for d in (0.5, 1.0, 2.0) for s in (1, -1)]
SWAP_RADIUS_MM = 6.0
SEARCH_CAP = 2_000_000          # cells one RF path search may expand before it counts as blocked


@dataclass
class State:
    """Each moved part's outline centre (mm, y down) and quarter turns from the board's own placement."""
    moves: dict[str, tuple[float, float, int]] = field(default_factory=dict)


# ------------------------------------------------------------------------------------------------ finding edaloop

class EdaloopMissing(RuntimeError):
    """edaloop, whose placement critic refine needs, can't be imported."""


def use_edaloop(path: str | Path | None = None) -> Path:
    """Make edaloop importable, from `path` (its repository or that repository's `src`) if given, else from wherever
    Python finds it, and return the package directory. Raises EdaloopMissing, saying how to fix it, when it isn't there.
    Worker processes are forked, so they inherit the import path set here."""
    if path is not None:
        root = Path(path).expanduser().resolve()
        src = next((d for d in (root / "src", root) if (d / "edaloop" / "__init__.py").is_file()), None)
        if src is None:
            raise EdaloopMissing(f"--edaloop {path}: no edaloop package there (looked for {root}/src/edaloop and {root}/edaloop)")
        if str(src) not in sys.path:
            sys.path.insert(0, str(src))
    try:
        import edaloop
        import edaloop.placement
        import edaloop.scripts.kicad_pcb
    except ModuleNotFoundError as e:
        if e.name and e.name.split(".")[0] != "edaloop":
            raise EdaloopMissing(f"edaloop was found but its dependency {e.name!r} wasn't: install edaloop's dependencies "
                                 f"in this environment (pip install -e /path/to/edaloop)") from e
        raise EdaloopMissing("refine needs edaloop's placement critic, and edaloop isn't importable. Pass --edaloop "
                             "/path/to/edaloop (the repository or its src), install it (pip install -e /path/to/edaloop, "
                             "or pip install 'edaroute[refine]'), or put its src on PYTHONPATH") from e
    return Path(edaloop.__file__).parent


# ------------------------------------------------------------------------------------------------ the critic, in a worker

_W: dict = {}


def _unpack_move(pose) -> tuple[float, float, int, bool]:
    if len(pose) > 3:
        return float(pose[0]), float(pose[1]), int(pose[2]), bool(pose[3])
    return float(pose[0]), float(pose[1]), int(pose[2]), False


def _init(board_path: str, chains_path: str | None, critic_cfg: dict | None = None):
    from edaloop import placement
    from edaloop.scripts.kicad_pcb import Board, load_chains
    board = Board(board_path)
    _W["board"] = board
    _W["home"] = {id(p): (p.x, p.y, p.ang, tuple(getattr(p, "layers", ()))) for p in board.pads}
    _W["by_ref"] = {}
    for p in board.pads:
        _W["by_ref"].setdefault(p.ref, []).append(p)
    _W["chains"] = load_chains(chains_path) if chains_path else ([], 0.3, {})
    _W["centre"] = {part.ref: _centre(part) for part in kicad.read(board_path).parts}
    chains, width, net_width = _W["chains"]
    _W["session"] = placement.CriticSession(
        board, chains, width, net_width, cfg={"search_cap": SEARCH_CAP, **(critic_cfg or {})},
    )


def _centre(part) -> tuple[float, float]:
    x0, y0, x1, y1 = part.box()
    return (x0 + x1) / 2, (y0 + y1) / 2


def _apply(moves: dict):
    """Put each pad of a moved part where `moves` takes it, from its home position; every other pad home."""
    board = _W["board"]
    for p in board.pads:
        p.x, p.y, p.ang, lyrs = _W["home"][id(p)]
        if hasattr(p, "layers") and lyrs:
            p.layers = list(lyrs)
    for ref, pose in moves.items():
        cx, cy, k, flipped = _unpack_move(pose)
        c0x, c0y = _W["centre"][ref]
        t = math.radians(90.0 * k)
        for p in _W["by_ref"].get(ref, []):
            dx = p.x - c0x
            dy = (-p.y + 2 * c0y if flipped else p.y) - c0y
            p.x = cx + dx * math.cos(t) + dy * math.sin(t)       # counter-clockwise seen from the top, y down (edaloop's)
            p.y = cy - dx * math.sin(t) + dy * math.cos(t)
            p.ang = (p.ang + 90.0 * k) % 360
            if flipped and hasattr(p, "layers"):
                p.layers = [("B.Cu" if l == "F.Cu" else "F.Cu" if l == "B.Cu" else l) for l in p.layers]


def _score(payload, full: bool = False):
    if isinstance(payload, tuple) and len(payload) == 2 and isinstance(payload[0], dict):
        moves, weights = payload
    else:
        moves, weights = payload, None
    _apply(moves)
    area_w = 0.0
    sess_weights = weights
    if weights and "board_area_mm2" in weights:
        area_w = float(weights["board_area_mm2"])
        sess_weights = {k: v for k, v in weights.items() if k != "board_area_mm2"}
    c = _W["session"].evaluate(moved_refs=set(moves), weights_override=sess_weights, full=False)
    total_cost = float(c.cost)
    if area_w > 0.0 and _W["board"].pads:
        xs = [p.x for p in _W["board"].pads]
        ys = [p.y for p in _W["board"].pads]
        area = (max(xs) - min(xs)) * (max(ys) - min(ys))
        total_cost = round(total_cost + area_w * area * 0.05, 4)
    return (total_cost, c.metrics, c.findings) if full else total_cost


# ------------------------------------------------------------------------------------------------ geometry and moves

class Layout:
    """Courtyard boxes with spatial grid acceleration, rotation locks, and isolation-moat barrier enforcement."""

    _CELL_MM = 5.0

    def __init__(self, board: kicad.Board, fixed: set[str], guidelines: guidelines_mod.PlacementGuidelines | None = None):
        self.parts = {p.ref: p for p in board.parts if p.pads}
        self.fixed = fixed
        self.outline = board.outline
        self.guidelines = guidelines
        self.home = {r: p.box() for r, p in self.parts.items()}
        self.centre0 = {r: _centre(p) for r, p in self.parts.items()}
        self._grid: dict[tuple[str, int, int], list[str]] = {}
        for r, part in self.parts.items():
            x0, y0, x1, y1 = self.home[r]
            for ix in range(math.floor(x0 / self._CELL_MM), math.floor(x1 / self._CELL_MM) + 1):
                for iy in range(math.floor(y0 / self._CELL_MM), math.floor(y1 / self._CELL_MM) + 1):
                    self._grid.setdefault((part.side, ix, iy), []).append(r)

    def box(self, ref: str, moves: dict):
        x0, y0, x1, y1 = self.home[ref]
        if ref not in moves:
            return x0, y0, x1, y1
        cx, cy, k, _ = _unpack_move(moves[ref])
        w, h = (y1 - y0, x1 - x0) if k % 2 else (x1 - x0, y1 - y0)
        return cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2

    def side_of(self, ref: str, moves: dict) -> str:
        s = self.parts[ref].side
        if ref in moves and _unpack_move(moves[ref])[3]:
            return "bottom" if s == "top" else "top"
        return s

    def overlaps(self, ref: str, moves: dict) -> int:
        a = self.box(ref, moves)
        side = self.side_of(ref, moves)
        cand_refs: set[str] = {r for r in moves if r != ref and r in self.parts and self.side_of(r, moves) == side}
        for ix in range(math.floor(a[0] / self._CELL_MM), math.floor(a[2] / self._CELL_MM) + 1):
            for iy in range(math.floor(a[1] / self._CELL_MM), math.floor(a[3] / self._CELL_MM) + 1):
                for other in self._grid.get((side, ix, iy), ()):
                    if other != ref and self.side_of(other, moves) == side:
                        cand_refs.add(other)
        n = 0
        gap = float(self.guidelines.body_clearance_mm) if self.guidelines else 0.0
        for other in cand_refs:
            b = self.box(other, moves)
            if min(a[2], b[2]) - max(a[0], b[0]) > -gap + 1e-6 and min(a[3], b[3]) - max(a[1], b[1]) > -gap + 1e-6:
                n += 1
        return n

    def inside(self, ref: str, moves: dict) -> bool:
        if not self.outline:
            return True
        x0, y0, x1, y1 = self.box(ref, moves)
        ox0, oy0, ox1, oy1 = self.outline
        margin = float(self.guidelines.edge_clearance_mm) if self.guidelines else 0.0
        if margin > 0.0:
            # Exempt edge connectors that intentionally sit within margin of Edge.Cuts in their home placement.
            hx0, hy0, hx1, hy1 = self.home[ref]
            if min(hx0 - ox0, hy0 - oy0, ox1 - hx1, oy1 - hy1) < margin - 1e-6:
                margin = 0.0
        return x0 >= ox0 + margin and y0 >= oy0 + margin and x1 <= ox1 - margin and y1 <= oy1 - margin

    def moat_ok(self, ref: str, moves: dict) -> bool:
        if not self.guidelines or not self.guidelines.moat_barriers:
            return True
        bx = self.box(ref, moves)
        hbx = self.home[ref]
        for moat in self.guidelines.moat_barriers:
            mx0, my0, mx1, my1 = moat.rect
            hits_now = min(bx[2], mx1) - max(bx[0], mx0) > 1e-6 and min(bx[3], my1) - max(bx[1], my0) > 1e-6
            if moat.is_allowed(ref):
                # Barrier parts (e.g. isolation transformer) must keep rotation and remain across the moat.
                if ref in moves and (_unpack_move(moves[ref])[2] % 4) != 0:
                    return False
                if not hits_now:
                    return False
            else:
                hits_home = min(hbx[2], mx1) - max(hbx[0], mx0) > 1e-6 and min(hbx[3], my1) - max(hbx[1], my0) > 1e-6
                if hits_now and not hits_home:
                    return False
        return True

    def height_ok(self, ref: str, moves: dict) -> bool:
        if not self.guidelines or not self.guidelines.height_keepouts:
            return True
        bx = self.box(ref, moves)
        side = self.side_of(ref, moves)
        h = self.guidelines.part_heights_mm.get(ref, 1.2)
        for hk in self.guidelines.height_keepouts:
            if hk.side not in ("both", side):
                continue
            kx0, ky0, kx1, ky1 = hk.rect
            if min(bx[2], kx1) - max(bx[0], kx0) > 1e-6 and min(bx[3], ky1) - max(bx[1], ky0) > 1e-6 and h > hk.max_height_mm + 1e-6:
                return False
        return True

    def bend_ok(self, ref: str, moves: dict) -> bool:
        if not self.guidelines or not self.guidelines.bend_zones:
            return True
        bx = self.box(ref, moves)
        for bz in self.guidelines.bend_zones:
            kx0, ky0, kx1, ky1 = bz.rect
            if min(bx[2], kx1) - max(bx[0], kx0) > 1e-6 and min(bx[3], ky1) - max(bx[1], ky0) > 1e-6:
                return False
        return True

    def dru_ok(self, ref: str, moves: dict) -> bool:
        if not self.guidelines or not self.guidelines.dru_clearances:
            return True
        part_classes = self._part_classes()
        ca = part_classes.get(ref, set())
        if not ca:
            return True
        a = self.box(ref, moves)
        side = self.side_of(ref, moves)
        for other in self.parts:
            if other == ref or self.side_of(other, moves) != side:
                continue
            cb = part_classes.get(other, set())
            req = 0.0
            for rule in self.guidelines.dru_clearances:
                ra, rb = rule.get("class_a", ""), rule.get("class_b", "*")
                if (ra in ca and (rb in cb or rb == "*")) or (ra in cb and (rb in ca or rb == "*")):
                    req = max(req, float(rule.get("clearance_mm", 0.0)))
            if req <= 0.0:
                continue
            b = self.box(other, moves)
            gap = math.hypot(max(a[0] - b[2], 0.0, b[0] - a[2]), max(a[1] - b[3], 0.0, b[1] - a[3]))
            if gap + 1e-6 < req:
                ha, hb = self.home[ref], self.home[other]
                hgap = math.hypot(max(ha[0] - hb[2], 0.0, hb[0] - ha[2]), max(ha[1] - hb[3], 0.0, hb[1] - ha[3]))
                if gap + 1e-6 < min(req, hgap):
                    return False
        return True

    def _part_classes(self) -> dict[str, set[str]]:
        if hasattr(self, "_cached_classes"):
            return self._cached_classes
        out: dict[str, set[str]] = {}
        hsi_nets = {str(p.get(k)) for p in (self.guidelines.hsi_pairs if self.guidelines else ()) for k in ("pos", "neg") if p.get(k)}
        pwr_nets = {str(r.get("net")) for r in (self.guidelines.power_rails if self.guidelines else ()) if r.get("net")}
        for ref, part in self.parts.items():
            cls = set()
            for pd in part.pads:
                n = pd.net
                if not n or n == "GND":
                    continue
                if n in hsi_nets or re.search(r"CLK|LVDS|DIFF|USB", n, re.IGNORECASE):
                    cls.add("HSI")
                elif n in pwr_nets or re.match(r"^(?:VDD|VCC|\+\d|VBAT|3V3|5V)", n, re.IGNORECASE):
                    cls.add("Power")
                elif re.search(r"^RF|ANT|LO_|IF_", n, re.IGNORECASE):
                    cls.add("RF")
                else:
                    cls.add("Default")
            out[ref] = cls
        self._cached_classes = out
        return out

    def legal(self, refs, moves: dict, before: dict) -> bool:
        return all(
            self.inside(r, moves)
            and self.moat_ok(r, moves)
            and self.height_ok(r, moves)
            and self.bend_ok(r, moves)
            and self.dru_ok(r, moves)
            and self.overlaps(r, moves) <= before[r]
            for r in refs
        )

    def candidates(
        self,
        ref: str,
        moves: dict,
        nudges: tuple[float, ...] | None = None,
        allow_turns: bool = True,
        allow_swaps: bool = True,
        allow_side_flip: bool = False,
        movable: set[str] | None = None,
    ) -> list[dict]:
        """The moves to try for one part, as whole new move sets."""
        cx, cy, k, flipped = _unpack_move(moves[ref]) if ref in moves else (*self.centre0[ref], 0, False)
        def _pack(x: float, y: float, rot_k: int, fl: bool):
            return (x, y, rot_k, True) if fl else (x, y, rot_k)

        steps = nudges or (0.25, 0.5, 1.0, 2.0)
        nudge_dirs = [(s * d, 0) for d in steps for s in (1, -1)] + [(0, s * d) for d in steps for s in (1, -1)]
        out = [{**moves, ref: _pack(cx + dx, cy + dy, k, flipped)} for dx, dy in nudge_dirs]
        rot_locked = bool(self.guidelines and self.guidelines.rotation_locked(ref))
        if allow_turns and not rot_locked:
            out += [{**moves, ref: _pack(cx, cy, (k + q) % 4, flipped)} for q in (1, 2, 3)]
        if allow_side_flip and not rot_locked and ref[0] in ("C", "R", "L"):
            out.append({**moves, ref: _pack(cx, cy, k, not flipped)})
        if allow_swaps:
            fp = self.parts[ref].footprint
            my_side = self.side_of(ref, moves)
            for other, part in self.parts.items():
                if other == ref or other in self.fixed or (movable is not None and other not in movable):
                    continue
                if part.footprint != fp or self.side_of(other, moves) != my_side:
                    continue
                ox, oy, ok, ofl = _unpack_move(moves[other]) if other in moves else (*self.centre0[other], 0, False)
                other_rot_locked = bool(self.guidelines and self.guidelines.rotation_locked(other))
                if (k != ok) and (rot_locked or other_rot_locked):
                    continue
                if math.hypot(ox - cx, oy - cy) <= SWAP_RADIUS_MM:
                    out.append({**moves, ref: _pack(ox, oy, k, flipped), other: _pack(cx, cy, ok, ofl)})
        return out

    def group_candidates(self, group: list[str], moves: dict) -> list[dict]:
        """Rigid-body translations of a coupled RF chain or power/support cluster."""
        base = {r: (_unpack_move(moves[r]) if r in moves else (*self.centre0[r], 0, False)) for r in group if r in self.centre0 and r not in self.fixed}
        if len(base) < 2:
            return []
        return [
            {**moves, **{r: ((cx + dx, cy + dy, k, True) if fl else (cx + dx, cy + dy, k)) for r, (cx, cy, k, fl) in base.items()}}
            for dx, dy in GROUP_NUDGES
        ]


def _chain_groups(chains: list, movable: set[str]) -> list[list[str]]:
    """Connected RF chain components among movable parts (size >= 2)."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    by_net: dict[str, list[str]] = {}
    for net, (ra, _), (rb, _) in chains:
        for r in (ra, rb):
            if r in movable:
                parent.setdefault(r, r)
                if r not in by_net.setdefault(net, []):
                    by_net[net].append(r)
    for refs in by_net.values():
        for r in refs[1:]:
            union(refs[0], r)
    comps: dict[str, list[str]] = {}
    for r in sorted(parent):
        comps.setdefault(find(r), []).append(r)
    return [g for g in comps.values() if len(g) >= 2]


REF = re.compile(r"\b[A-Z]{1,3}\d+[A-Z]?\b")


def named_parts(findings, board, parts: set[str], focus: tuple[str, ...] = (), gl: guidelines_mod.PlacementGuidelines | None = None) -> list[str]:
    """The parts the critic's findings (and active stage focus) name, highest-priority findings first."""
    order = []
    rank = {"blocked": 0, "over_floor": 1, "hsi": 1, "limiter": 1, "thermal": 2, "decoupling": 2, "escape": 2}
    for fid, msg, _ in sorted(findings, key=lambda f: rank.get(f[0].split(":")[-1], rank.get(f[0].split(":")[1], 3))):
        kind = fid.split(":")[1]
        if kind == "rf":
            net = fid.split(":")[2]
            refs = sorted({p.ref for p in board.net_pads(net)})
        else:
            refs = REF.findall(msg)
        for r in refs:
            if r in parts and r not in order:
                order.append(r)
    if gl is not None and focus:
        if any(k in focus for k in ("power", "decoupling")):
            for rail in gl.power_rails:
                src = str(rail.get("source") or "").split(".", 1)[0]
                if src in parts and src not in order:
                    order.append(src)
                for lp in (rail.get("loads") or {}):
                    lr = str(lp).split(".", 1)[0]
                    if lr in parts and lr not in order:
                        order.append(lr)
        if "thermal" in focus:
            for ref in sorted(gl.part_watts):
                if ref in parts and ref not in order:
                    order.append(ref)
        if "hsi" in focus:
            for pair in gl.hsi_pairs:
                for net_key in ("pos", "neg"):
                    for p in board.net_pads(str(pair.get(net_key) or "")):
                        if p.ref in parts and p.ref not in order:
                            order.append(p.ref)
    return order


# ------------------------------------------------------------------------------------------------ the move log

def describe_move(before: dict, after: dict, centre0: dict, n_pass: int, cost_before: float, cost_after: float) -> dict:
    """One kept move, for the report: each part it changed, how far its outline's centre moved (dx, dy in mm, the
    board's axes, y down) and how far it turned (degrees counter-clockwise seen from the top, about that centre), and
    where it ended up. Applying the dx, dy and rotation of each kept move in turn, from the board's own placement,
    replays the run (`replay_state`)."""
    parts = []
    for ref in sorted(r for r in after if after[r] != before.get(r)):
        x0, y0, k0, f0 = _unpack_move(before[ref]) if ref in before else (*centre0[ref], 0, False)
        x1, y1, k1, f1 = _unpack_move(after[ref])
        rec = {"ref": ref, "dx": round(x1 - x0, 6), "dy": round(y1 - y0, 6), "rotation": 90 * ((k1 - k0) % 4),
               "x": round(x1, 6), "y": round(y1, 6), "quarter_turns": k1 % 4}
        if f0 != f1:
            rec["side_flip"] = True
        parts.append(rec)
    same_shift = len(parts) > 1 and all(
        p["rotation"] == 0 and not p.get("side_flip") and abs(p["dx"] - parts[0]["dx"]) < 1e-6 and abs(p["dy"] - parts[0]["dy"]) < 1e-6
        for p in parts
    )
    kind = "group_nudge" if same_shift else "swap" if len(parts) > 1 else "flip" if parts and parts[0].get("side_flip") else "turn" if parts and parts[0]["rotation"] else "nudge"
    return {"pass": n_pass, "kind": kind, "parts": parts, "cost_before": cost_before, "cost_after": cost_after}


def move_text(move: dict) -> str:
    if move["kind"] == "group_nudge":
        p = move["parts"][0]
        refs = ", ".join(x["ref"] for x in move["parts"])
        return f"group [{refs}] nudge ({p['dx']:+g}, {p['dy']:+g}) mm"
    if move["kind"] == "swap":
        return f"swap {' <-> '.join(p['ref'] for p in move['parts'])}"
    p = move["parts"][0]
    if move["kind"] == "flip":
        return f"{p['ref']} flip side"
    if move["kind"] == "turn":
        return f"{p['ref']} turn {p['rotation']}"
    return f"{p['ref']} nudge ({p['dx']:+g}, {p['dy']:+g}) mm"


def placements(state: dict) -> dict:
    """Where each moved part ended up: its outline's centre (mm, y down) and quarter turns from the board's own."""
    out = {}
    for r, pose in sorted(state.items()):
        x, y, k, fl = _unpack_move(pose)
        rec = {"x": round(x, 6), "y": round(y, 6), "quarter_turns": k % 4}
        if fl:
            rec["side_flip"] = True
        out[r] = rec
    return out


def replay_state(board: kicad.Board, report: dict) -> dict:
    """The move set a refine report's kept moves lead to, applied one by one from the board's own placement. Checks
    each part lands where the report says that move left it."""
    centre0 = {p.ref: _centre(p) for p in board.parts if p.pads}
    state: dict = {}
    for i, move in enumerate(report["kept"]):
        for p in move["parts"]:
            x0, y0, k0 = state[p["ref"]] if p["ref"] in state else (*centre0[p["ref"]], 0)
            state[p["ref"]] = x0 + p["dx"], y0 + p["dy"], (k0 + round(p["rotation"] / 90)) % 4
            x, y, k = state[p["ref"]]
            if math.hypot(x - p["x"], y - p["y"]) > 1e-4 or k != p["quarter_turns"]:
                raise ValueError(f"move {i + 1} ({p['ref']}) doesn't land where the report says: is this the board it refined?")
    return state


def replay(board_path: Path, report: dict, out_path: Path, strip_routing: bool = False, zones: str = "refill", log=print) -> dict:
    """Write `out_path`: `board_path` with a refine report's kept moves applied, as refine wrote it."""
    state = replay_state(kicad.read(board_path), report)
    importer.place_parts(board_path, out_path, state, strip_routing=strip_routing)
    zone_report = settle_zones(out_path, zones, strip_routing, log)
    log(f"replayed {len(report['kept'])} moves, {len(state)} parts moved; wrote {out_path}")
    return {"moved": sorted(state), "placements": placements(state), "zones": zone_report}


# ------------------------------------------------------------------------------------------------ zone fills

ZONE_MODES = ("refill", "strip", "keep")


def _is_kicad11_board(board_path: Path | None) -> bool:
    if board_path is None or not Path(board_path).is_file():
        return False
    try:
        head = Path(board_path).read_text(errors="replace")[:4096]
        if "(transform" in head:
            return True
        m = re.search(r"\(version\s+(\d+)", head)
        if m and int(m.group(1)) >= 20260601:
            return True
        return "(transform " in Path(board_path).read_text(errors="replace")
    except OSError:
        return False


def kicad_cli(board_path: Path | None = None) -> str | None:
    """kicad-cli: $KICAD_CLI, KiCad 11 nightly auto-detect for KiCad 11 boards, edaloop.toolchain, PATH, or app bundle."""
    if os.environ.get("KICAD_CLI"):
        return os.environ["KICAD_CLI"]
    need_k11 = _is_kicad11_board(board_path)
    tc_cli = None
    try:
        from edaloop import toolchain as _tc
        cand = _tc.paths().get("kicad_cli")
        if cand and (Path(cand).exists() or shutil.which(cand)):
            tc_cli = shutil.which(cand) or cand
    except ImportError:
        pass

    if need_k11:
        nightly_candidates = [
            Path.home() / "Applications" / "KiCad-nightly" / "KiCad.app" / "Contents" / "MacOS" / "kicad-cli",
            Path("/Applications") / "KiCad-nightly" / "KiCad.app" / "Contents" / "MacOS" / "kicad-cli",
        ]
        # Prefer tc_cli if it already points to a nightly/v11 CLI
        if tc_cli and ("nightly" in tc_cli.lower() or "11" in tc_cli):
            return tc_cli
        for n in nightly_candidates:
            if n.exists():
                return str(n)
    if tc_cli:
        return tc_cli
    found = shutil.which("kicad-cli")
    if found:
        return found
    bundle = Path("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")
    return str(bundle) if bundle.exists() else None


def _zone_counts(path: Path) -> tuple[int, int]:
    """(zones, filled polygons) in a board file."""
    root, _ = importer.spans(Path(path).read_text())
    zones = [c for c in root[3] if c[0] == "zone"]
    return len(zones), sum(1 for z in zones for c in z[3] if c[0] == "filled_polygon")


def settle_zones(path: Path, mode: str = "refill", strip_routing: bool = False, log=print) -> dict:
    """Leave no zone fill in `path` that was filled before the parts moved. A fill from before overlaps the moved pads,
    and KiCad's DRC reports clearance and mask-bridge errors in it that a refill makes vanish.
    - refill: KiCad refills every zone and saves the board (`kicad-cli pcb drc --refill-zones --save-board`). If
      kicad-cli is missing or fails, the fills are stripped instead and the reason recorded.
    - strip: the fills are removed and the zone outlines kept; KiCad refills them when the board is opened or checked
      with `--refill-zones`.
    - keep: the old fills stay, recorded as stale.
    Returns what was done, for the report."""
    if mode not in ZONE_MODES:
        raise ValueError(f"zone mode {mode!r}: one of {', '.join(ZONE_MODES)}")
    zones, fills = _zone_counts(path)
    if not zones:
        return {"zones": 0, "fills": "none"}
    if strip_routing:
        return {"zones": zones, "fills": "stripped", "why": "--strip-routing removes zone fills"}
    if mode == "keep":
        log(f"zones: {zones} kept with their fills from before the moves; refill before DRC")
        return {"zones": zones, "fills": "stale", "why": "--zones keep"}
    why = "--zones strip"
    if mode == "refill":
        cli = kicad_cli(path)
        if cli is None:
            why = "kicad-cli not found (set KICAD_CLI)"
        else:
            with tempfile.TemporaryDirectory() as d:
                try:
                    r = subprocess.run([cli, "pcb", "drc", "--refill-zones", "--save-board", "--format", "json",
                                        "-o", str(Path(d) / "drc.json"), str(path)], check=False, capture_output=True, text=True, timeout=900)
                    ok, detail = r.returncode == 0, (r.stderr or r.stdout).strip().splitlines()[-1:] or [""]
                except (OSError, subprocess.TimeoutExpired) as e:
                    ok, detail = False, [str(e)]
            if ok:
                _, fills = _zone_counts(path)
                log(f"zones: {zones} refilled by KiCad ({fills} filled polygons)")
                return {"zones": zones, "fills": "refilled", "filled_polygons": fills}
            why = f"kicad-cli failed to refill: {detail[0]}"
            if "(transform" in Path(path).read_text(errors="replace"):
                why += " (KiCad 11 (transform ...) boards require KiCad 11 kicad-cli)"
    importer.place_parts(path, path, {}, strip_routing=False, strip_fills=True)
    log(f"zones: {zones} fills stripped ({why}); KiCad refills them on open, or DRC with --refill-zones")
    return {"zones": zones, "fills": "stripped", "why": why}


# ------------------------------------------------------------------------------------------------ the search

def default_chains(board_path: Path) -> Path:
    """The chain spec `edaloop build` writes beside a board: chains_<name>.yaml for <name>.kicad_pcb."""
    return Path(board_path).parent / f"chains_{Path(board_path).stem}.yaml"


def find_chains(board_path: Path, chains_path: Path | None = None, *, optional: bool = False) -> Path | None:
    """`chains_path`, or the one beside the board. Raises FileNotFoundError unless `optional=True` and none is named."""
    if chains_path is not None:
        if not Path(chains_path).is_file():
            raise FileNotFoundError(f"chain spec {chains_path}: no such file")
        return Path(chains_path)
    found = default_chains(board_path)
    if not found.is_file():
        if optional:
            return None
        raise FileNotFoundError(f"no chain spec given, and none beside the board ({found}, as edaloop build writes it); "
                                f"name one: edaroute refine BOARD CHAINS OUT")
    return found


def refine(
    board_path: Path,
    chains_path: Path | None,
    out_path: Path,
    fixed: str | None = None,
    budget_s: float = 600.0,
    passes: int = 10,
    workers: int | None = None,
    strip_routing: bool = False,
    zones: str = "refill",
    edaloop: str | Path | None = None,
    log=print,
    *,
    guidelines: Path | dict | guidelines_mod.PlacementGuidelines | None = None,
    profile: str | None = None,
    lock_rotation: str | None = None,
    analytical_seed: bool | None = None,
    dru_path: Path | None = None,
    allow_no_chains: bool = False,
) -> dict:
    """Refine `board_path` with single- or multi-stage mixed-weighting guidelines and write `out_path`."""
    if zones not in ZONE_MODES:
        raise ValueError(f"zone mode {zones!r}: one of {', '.join(ZONE_MODES)}")
    use_edaloop(edaloop)
    chains_path = find_chains(board_path, chains_path, optional=bool(allow_no_chains or profile or guidelines))
    log(f"chains: {chains_path or '(none)'}")
    default_dru = dru_path or (board_path.with_suffix(".kicad_dru") if board_path.with_suffix(".kicad_dru").exists() else None)
    gl = guidelines if isinstance(guidelines, guidelines_mod.PlacementGuidelines) else guidelines_mod.load_guidelines(
        guidelines_path=guidelines, profile=profile, chains_path=chains_path, lock_rotation=lock_rotation,
        dru_path=default_dru, edaloop_path=guidelines_mod.find_edaloop_yaml(board_path),
    )
    board = kicad.read(board_path)
    held = {
        p.ref for p in board.parts
        if p.locked
        or (fixed and re.search(fixed, p.ref))
        or any(re.search(pat, p.ref) for pat in gl.fixed)
    }
    layout = Layout(board, held, guidelines=gl)
    movable = {r for r in layout.parts if r not in held}
    before = {r: layout.overlaps(r, {}) for r in layout.parts}
    critic_cfg = {}
    if gl.hsi_pairs:
        critic_cfg["hsi_pairs"] = gl.hsi_pairs
    if gl.power_rails:
        critic_cfg["power_rails"] = gl.power_rails
    if gl.part_watts:
        critic_cfg["part_watts"] = gl.part_watts
    if gl.proximity:
        critic_cfg["proximity"] = gl.proximity
    if gl.moat_barriers:
        critic_cfg["moats"] = [m.critic_row() for m in gl.moat_barriers]

    t0 = time.time()
    ctx = mp.get_context("fork")
    with ctx.Pool(
        workers or max(1, mp.cpu_count() - 1),
        initializer=_init,
        initargs=(str(board_path), str(chains_path) if chains_path else None, critic_cfg),
    ) as pool:
        _init(str(board_path), str(chains_path) if chains_path else None, critic_cfg)
        state: dict = {}
        rf_nets_set = {c[0] for c in _W["chains"][0]}
        rf_parts = {p.ref for n in rf_nets_set for p in _W["board"].net_pads(n)}
        rf_groups = _chain_groups(_W["chains"][0], movable)
        cluster_groups = list(gl.rigid_clusters) + rf_groups

        init_weights = gl.stages[0].weights if gl.stages else None
        cost, metrics, findings = _score((state, init_weights), full=True)
        start = (cost, metrics)
        log(f"start ({gl.profile}): cost {cost:.1f}, {len(findings)} findings")

        use_analytical = gl.analytical_seed if analytical_seed is None else bool(analytical_seed)
        analytical_report: dict | None = None
        if use_analytical and movable:
            target_xy = analytical.quadratic_global_place(
                board, held, guidelines=gl, rf_nets=rf_nets_set,
                hsi_pairs=gl.hsi_pairs, power_rails=gl.power_rails,
            )
            seed_state = analytical.legalize_placement(
                board, target_xy, held, guidelines=gl, rf_nets=rf_nets_set,
            )
            seed_clean = {r: pose for r, pose in seed_state.items() if r in movable and pose[:2] != layout.centre0.get(r)}
            if seed_clean and layout.legal(list(seed_clean), seed_clean, before):
                scost, smetrics, sfindings = _score((seed_clean, init_weights), full=True)
                adopted = scost < cost - 1e-6
                analytical_report = {
                    "ran": True, "adopted": adopted, "seed_cost": round(scost, 3), "start_cost": round(cost, 3),
                }
                if adopted:
                    state, cost, metrics, findings = seed_clean, scost, smetrics, sfindings
                    log(f"analytical seed ({len(seed_clean)} parts): cost {start[0]:.1f} -> {cost:.1f}")
            else:
                analytical_report = {"ran": True, "adopted": False, "seed_cost": round(cost, 3), "start_cost": round(cost, 3)}

        kept = []
        stage_reports = []
        global_pass = 0
        total_frac = sum(max(0.05, s.budget_fraction) for s in gl.stages) or 1.0

        for stage in gl.stages:
            if time.time() - t0 > budget_s:
                break
            stage_t0 = time.time()
            stage_budget = budget_s * (max(0.05, stage.budget_fraction) / total_frac)
            stage_deadline = min(t0 + budget_s, stage_t0 + stage_budget)
            stage_weights = stage.weights or None
            stage_movable = (movable - rf_parts) if "rf" in stage.lock_classes else movable
            cost, metrics, findings = _score((state, stage_weights), full=True)
            stage_start_cost = cost
            stage_kept_start = len(kept)
            stage_passes = stage.passes if stage.passes is not None else passes

            for _sp in range(stage_passes):
                global_pass += 1
                improved = False
                for ref in named_parts(findings, _W["board"], stage_movable, focus=stage.focus, gl=gl):
                    if time.time() > stage_deadline:
                        break
                    cands = [
                        c for c in layout.candidates(
                            ref, state,
                            nudges=stage.nudges,
                            allow_turns=stage.allow_turns,
                            allow_swaps=stage.allow_swaps,
                            allow_side_flip=stage.allow_side_flip,
                            movable=stage_movable,
                        )
                        if layout.legal([r for r in c if c[r] != state.get(r)], c, before)
                    ]
                    if not cands:
                        continue
                    scores = pool.map(_score, [(c, stage_weights) for c in cands])
                    best = min(range(len(cands)), key=scores.__getitem__)
                    if scores[best] < cost - 1e-6:
                        move = describe_move(state, cands[best], layout.centre0, global_pass, cost, scores[best])
                        move["stage"] = stage.name
                        log(f"pass {global_pass} [{stage.name}]: {move_text(move)}: cost {cost:.1f} -> {scores[best]:.1f}")
                        kept.append(move)
                        state, cost, improved = cands[best], scores[best], True
                cost, metrics, findings = _score((state, stage_weights), full=True)
                rf_findings = [f for f in findings if f[0].startswith(("placement:rf:", "placement:hsi:", "placement:decoupling:"))]
                if stage.allow_group_nudges and cluster_groups and (rf_findings or stage.focus):
                    touched = set(named_parts(rf_findings or findings, _W["board"], stage_movable, focus=stage.focus, gl=gl))
                    for group in cluster_groups:
                        if time.time() > stage_deadline:
                            break
                        if any(r not in stage_movable for r in group) or not touched.intersection(group):
                            continue
                        gcands = [
                            c for c in layout.group_candidates(group, state)
                            if layout.legal([r for r in c if c[r] != state.get(r)], c, before)
                        ]
                        if not gcands:
                            continue
                        gscores = pool.map(_score, [(c, stage_weights) for c in gcands])
                        gbest = min(range(len(gcands)), key=gscores.__getitem__)
                        if gscores[gbest] < cost - 1e-6:
                            move = describe_move(state, gcands[gbest], layout.centre0, global_pass, cost, gscores[gbest])
                            move["stage"] = stage.name
                            log(f"pass {global_pass} [{stage.name}]: {move_text(move)}: cost {cost:.1f} -> {gscores[gbest]:.1f}")
                            kept.append(move)
                            state, cost, improved = gcands[gbest], gscores[gbest], True
                            cost, metrics, findings = _score((state, stage_weights), full=True)
                            touched = set(named_parts(findings, _W["board"], stage_movable, focus=stage.focus, gl=gl))
                if not improved or time.time() > stage_deadline:
                    break

            stage_reports.append({
                "name": stage.name,
                "start_cost": stage_start_cost,
                "end_cost": cost,
                "moves_kept": len(kept) - stage_kept_start,
                "seconds": round(time.time() - stage_t0, 2),
                "weights": dict(stage.weights),
            })

    importer.place_parts(board_path, out_path, state, strip_routing=strip_routing)
    zone_report = settle_zones(out_path, zones, strip_routing, log)
    log(f"end ({gl.profile}): cost {start[0]:.1f} -> {cost:.1f} in {time.time() - t0:.0f} s, {len(state)} parts moved; wrote {out_path}")
    return {
        "chains": str(chains_path),
        "profile": gl.profile,
        "stages": stage_reports,
        "start_cost": start[0],
        "cost": cost,
        "start": start[1],
        "metrics": metrics,
        "moved": sorted(state),
        "kept": kept,
        "placements": placements(state),
        "zones": zone_report,
        **({"analytical_seed": analytical_report} if analytical_report is not None else {}),
        "seconds": round(time.time() - t0),
    }


def _surrogate_cost(board: kicad.Board, layout: Layout, state: dict) -> float:
    """Fast deterministic HPWL surrogate when no external scorer is injected."""
    total = 0.0
    for net, members in board.nets.items():
        if net.upper() == "GND":
            continue
        pts = []
        for ref, _ in members:
            if ref in layout.parts:
                bx = layout.box(ref, state)
                pts.append(((bx[0] + bx[2]) * 0.5, (bx[1] + bx[3]) * 0.5))
        if len(pts) >= 2:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            total += (max(xs) - min(xs)) + (max(ys) - min(ys))
    return round(total, 6)


def parallel_tempering_refine(
    board_path: Path,
    chains_path: Path | None = None,
    out_path: Path | None = None,
    *,
    replicas: int = 4,
    steps: int = 40,
    t_min: float = 0.2,
    t_max: float = 5.0,
    swap_every: int = 5,
    seed: int = 0,
    fixed: str | None = None,
    guidelines: Path | dict | guidelines_mod.PlacementGuidelines | None = None,
    profile: str | None = None,
    scorer=None,
    strip_routing: bool = False,
    zones: str = "refill",
) -> dict:
    """Replica-exchange parallel tempering over legal placement states ranked by critic or surrogate."""
    import random

    board = kicad.read(board_path)
    gl = guidelines if isinstance(guidelines, guidelines_mod.PlacementGuidelines) else guidelines_mod.load_guidelines(
        guidelines_path=guidelines, profile=profile, chains_path=chains_path,
        edaloop_path=guidelines_mod.find_edaloop_yaml(board_path),
    )
    held = {
        p.ref for p in board.parts
        if p.locked
        or (fixed and re.search(fixed, p.ref))
        or any(re.search(pat, p.ref) for pat in gl.fixed)
    }
    layout = Layout(board, held, guidelines=gl)
    movable = sorted(r for r in layout.parts if r not in held)
    before = {r: layout.overlaps(r, {}) for r in layout.parts}

    def eval_state(st: dict) -> float:
        if scorer is not None:
            return float(scorer(st))
        return _surrogate_cost(board, layout, st)

    rng = random.Random(seed)
    n_rep = max(2, int(replicas))
    if n_rep == 1:
        temps = [t_min]
    else:
        ratio = (max(t_max, t_min + 1e-6) / max(t_min, 1e-6)) ** (1.0 / (n_rep - 1))
        temps = [t_min * (ratio ** k) for k in range(n_rep)]

    states: list[dict] = [{} for _ in range(n_rep)]
    base_cost = eval_state({})
    costs: list[float] = [base_cost for _ in range(n_rep)]
    best_state: dict = {}
    best_cost = base_cost
    accepted = 0
    replica_swaps = 0

    for step in range(max(1, int(steps))):
        if not movable:
            break
        for i in range(n_rep):
            ref = rng.choice(movable)
            cands = layout.candidates(ref, states[i], nudges=(0.5, 1.0, 2.0), allow_swaps=False, movable=set(movable))
            legal_cands = [c for c in cands if layout.legal([r for r in c if c[r] != states[i].get(r)], c, before)]
            if not legal_cands:
                continue
            cand = rng.choice(legal_cands)
            c_new = eval_state(cand)
            delta = c_new - costs[i]
            if delta <= 0.0 or rng.random() < math.exp(-delta / max(temps[i], 1e-6)):
                states[i] = cand
                costs[i] = c_new
                accepted += 1
                if c_new < best_cost - 1e-9:
                    best_cost = c_new
                    best_state = dict(cand)

        if swap_every > 0 and (step + 1) % swap_every == 0:
            offset = (step // swap_every) % 2
            for i in range(offset, n_rep - 1, 2):
                d_beta = (1.0 / max(temps[i], 1e-6)) - (1.0 / max(temps[i + 1], 1e-6))
                d_e = costs[i + 1] - costs[i]
                exponent = min(50.0, d_beta * d_e)
                if exponent >= 0.0 or rng.random() < math.exp(exponent):
                    states[i], states[i + 1] = states[i + 1], states[i]
                    costs[i], costs[i + 1] = costs[i + 1], costs[i]
                    replica_swaps += 1

    if out_path is not None:
        importer.place_parts(board_path, out_path, best_state, strip_routing=strip_routing)
        settle_zones(out_path, zones, strip_routing)

    return {
        "replicas": n_rep,
        "steps": steps,
        "start_cost": round(base_cost, 6),
        "best_cost": round(best_cost, 6),
        "accepted_proposals": accepted,
        "replica_swaps": replica_swaps,
        "moved": sorted(best_state),
        "placements": placements(best_state),
        "temperatures": [round(t, 4) for t in temps],
    }

