"""Read a .kicad_pcb as parts for placement: each footprint's side, outline, lock, and its pads' board positions and nets.

The pad transform is edaloop's (edaloop/scripts/kicad_pcb.py, validated to 0.000 mm against pcbnew's GetPosition() over
all 1,450 pads of a two-sided board). edaloop stays the authority on it; this is a copy so edaroute needs no edaloop
install. Two of its findings matter here:
- one transform serves both sides: KiCad stores a flipped footprint's local coordinates already flipped;
- a pad's own angle in the file is absolute, so it isn't added to the footprint's.

Coordinates stay KiCad's: millimetres, y down.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path


def sexp(s: str, i: int = 0):
    """Minimal S-expression reader, as edaloop's. Returns (node, next_index); atoms are str."""
    n = len(s)
    while i < n and s[i] in " \t\r\n":
        i += 1
    if s[i] == "(":
        out = []
        i += 1
        while True:
            while i < n and s[i] in " \t\r\n":
                i += 1
            if s[i] == ")":
                return out, i + 1
            v, i = sexp(s, i)
            out.append(v)
    if s[i] == '"':
        buf = []
        i += 1
        while s[i] != '"':
            if s[i] == "\\":
                i += 1
            buf.append(s[i])
            i += 1
        return "".join(buf), i + 1
    j = i
    while j < n and s[j] not in ' \t\r\n()"':
        j += 1
    return s[i:j], j


def kids(node, tag):
    return [c for c in node if isinstance(c, list) and c and c[0] == tag]


def kid(node, tag):
    g = kids(node, tag)
    return g[0] if g else None


def pose(fp) -> tuple[float, float, float]:
    """A footprint's origin and rotation in degrees, as edaloop's scripts/kicad_pcb.footprint_pose reads it.

    KiCad 10 writes (at x y rot); KiCad 11 (file version 20261031) writes (transform (translate x y) (rotate rot)
    (scale 1 1)), a flipped footprint still at scale 1 1 with its local coordinates already flipped. A scale or a part
    of a transform this doesn't know is refused, since applying it wrongly would put every pad somewhere else."""
    at = kid(fp, "at")
    if at is not None:
        return float(at[1]), float(at[2]), float(at[3]) if len(at) > 3 else 0.0
    tr = kid(fp, "transform")
    if tr is None:
        raise ValueError("a footprint with neither (at ...) nor (transform ...)")
    other = [c[0] for c in tr[1:] if isinstance(c, list) and c[0] not in ("translate", "rotate", "scale")]
    scale = kid(tr, "scale")
    if other or (scale is not None and (float(scale[1]), float(scale[2])) != (1.0, 1.0)):
        raise ValueError(f"a footprint transform this reader can't apply: {other or ['scale', scale[1], scale[2]]}")
    move, turn = kid(tr, "translate"), kid(tr, "rotate")
    return (float(move[1]) if move else 0.0, float(move[2]) if move else 0.0, float(turn[1]) if turn else 0.0)


def place(fx: float, fy: float, frot_deg: float, px: float, py: float) -> tuple[float, float]:
    """A footprint-local point's board position (edaloop's transform)."""
    t = math.radians(frot_deg)
    return fx + px * math.cos(t) + py * math.sin(t), fy - px * math.sin(t) + py * math.cos(t)


@dataclass
class Pad:
    number: str
    x: float
    y: float
    hx: float               # half sizes, in the pad's own frame
    hy: float
    angle: float            # absolute, degrees
    net: str


@dataclass
class Part:
    ref: str
    side: str               # "top" or "bottom"
    x: float                # footprint origin
    y: float
    rotation: float         # degrees
    locked: bool
    pads: list[Pad] = field(default_factory=list)
    courtyard: list[tuple[float, float]] = field(default_factory=list)   # board positions of its courtyard's points
    footprint: str = ""     # library name, such as "Capacitor_SMD:C_0402_1005Metric"

    def box(self, margin: float = 0.25) -> tuple[float, float, float, float]:
        """The part's outline as (x0, y0, x1, y1): its courtyard's bounding box, or failing that its pads' plus margin."""
        if self.courtyard:
            xs, ys = zip(*self.courtyard)
            return min(xs), min(ys), max(xs), max(ys)
        pts = []
        for p in self.pads:
            r = math.hypot(p.hx, p.hy)
            pts += [(p.x - r, p.y - r), (p.x + r, p.y + r)]
        if not pts:
            return self.x - margin, self.y - margin, self.x + margin, self.y + margin
        xs, ys = zip(*pts)
        return min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin


@dataclass
class Board:
    parts: list[Part]
    outline: tuple[float, float, float, float] | None   # Edge.Cuts bounding box
    copper_layers: list[str] = field(default_factory=lambda: ["F.Cu", "B.Cu"])
    zone_nets: set[str] = field(default_factory=set)

    @property
    def nets(self) -> dict[str, list[tuple[str, Pad]]]:
        out: dict[str, list[tuple[str, Pad]]] = {}
        for part in self.parts:
            for pad in part.pads:
                if pad.net:
                    out.setdefault(pad.net, []).append((part.ref, pad))
        return out


def _points(item) -> list[tuple[float, float]]:
    """Local points of a graphic item: line, rect, poly, circle, arc."""
    pts = []
    for tag in ("start", "end", "mid", "center"):
        k = kid(item, tag)
        if k:
            pts.append((float(k[1]), float(k[2])))
    p = kid(item, "pts")
    if p:
        pts += [(float(xy[1]), float(xy[2])) for xy in kids(p, "xy")]
    if item[0] in ("fp_circle", "gr_circle") and kid(item, "center") and kid(item, "end"):
        (cx, cy), (ex, ey) = (float(kid(item, "center")[1]), float(kid(item, "center")[2])), (float(kid(item, "end")[1]), float(kid(item, "end")[2]))
        r = math.hypot(ex - cx, ey - cy)
        pts += [(cx - r, cy - r), (cx + r, cy + r), (cx - r, cy + r), (cx + r, cy - r)]
    return pts


def _pad_pose(pd) -> tuple[float, float, float]:
    """A pad's footprint-local (x, y) and board-frame angle from `(at ...)` or KiCad 11 `(transform ...)`."""
    pat = kid(pd, "at")
    if pat is not None:
        return float(pat[1]), float(pat[2]), float(pat[3]) if len(pat) > 3 else 0.0
    tr = kid(pd, "transform")
    if tr is None:
        raise ValueError("a pad with neither (at ...) nor (transform ...)")
    other = [c[0] for c in tr[1:] if isinstance(c, list) and c[0] not in ("translate", "rotate", "scale")]
    scale = kid(tr, "scale")
    if other or (scale is not None and (float(scale[1]), float(scale[2])) != (1.0, 1.0)):
        raise ValueError(f"a pad transform this reader can't apply: {other or ['scale', scale[1], scale[2]]}")
    move, turn = kid(tr, "translate"), kid(tr, "rotate")
    return (float(move[1]) if move else 0.0, float(move[2]) if move else 0.0, float(turn[1]) if turn else 0.0)


def read(path: Path) -> Board:
    root, _ = sexp(Path(path).read_text())
    parts, seen = [], {}
    for fp in kids(root, "footprint"):
        fx, fy, frot = pose(fp)
        ref = ""
        for pr in kids(fp, "property"):
            if len(pr) > 2 and pr[1] == "Reference":
                ref = pr[2]
        if not ref:
            ref = "FP"
        if ref in seen:                                   # duplicate references (logos, fiducials) still get a node each
            seen[ref] += 1
            ref = f"{ref}_{seen[ref]}"
        else:
            seen[ref] = 0
        layer = (kid(fp, "layer") or ["", "F.Cu"])[1]
        locked = bool(kids(fp, "locked")) or "locked" in fp
        part = Part(ref, "bottom" if layer.startswith("B.") else "top", fx, fy, frot, locked, footprint=str(fp[1]))
        for pd in kids(fp, "pad"):
            px, py, pang = _pad_pose(pd)
            ax, ay = place(fx, fy, frot, px, py)
            sz = kid(pd, "size")
            nk = kid(pd, "net")
            part.pads.append(Pad(str(pd[1]), ax, ay, float(sz[1]) / 2, float(sz[2]) / 2,
                                 pang, nk[-1] if nk and len(nk) > 1 else ""))
        crt = "B.CrtYd" if part.side == "bottom" else "F.CrtYd"
        for item in fp:
            if isinstance(item, list) and item and item[0].startswith("fp_") and (kid(item, "layer") or ["", ""])[1] == crt:
                part.courtyard += [place(fx, fy, frot, px, py) for px, py in _points(item)]
        parts.append(part)
    edge = []
    for item in root:
        if isinstance(item, list) and item and item[0].startswith("gr_") and (kid(item, "layer") or ["", ""])[1] == "Edge.Cuts":
            edge += _points(item)
    outline = None
    if edge:
        xs, ys = zip(*edge)
        outline = (min(xs), min(ys), max(xs), max(ys))
    all_cu: list[str] = []
    sig_cu: list[str] = []
    layers_blk = kid(root, "layers")
    if layers_blk:
        for entry in layers_blk[1:]:
            if isinstance(entry, list) and len(entry) >= 2 and str(entry[1]).endswith(".Cu"):
                lname = str(entry[1])
                all_cu.append(lname)
                if len(entry) < 3 or str(entry[2]) == "signal":
                    sig_cu.append(lname)
    copper_layers = sig_cu if len(sig_cu) >= 2 else (all_cu or ["F.Cu", "B.Cu"])
    zone_nets: set[str] = set()
    for z in kids(root, "zone"):
        if kids(z, "keepout"):
            continue
        zn = kid(z, "net_name")
        if zn and len(zn) >= 2 and str(zn[1]):
            zone_nets.add(str(zn[1]))
    return Board(parts, outline, copper_layers=copper_layers, zone_nets=zone_nets)
