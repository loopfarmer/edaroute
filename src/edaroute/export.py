"""Export a placed KiCad board to Bookshelf for Cypress, with net classes and per-net weights.

Writes <name>.aux, .nodes, .nets, .pl, .scl and .wts, plus <name>.classes.json, which records each net's class and how
the files map back to the board.

Conventions, as Cypress's own converter (pcb-util/bookshelf_converter.py) and its benchmarks have them:
- integer units of 0.1 mm (UNIT_MM), with the board's outline at the origin;
- a part's .nodes size is its outline's box as placed, so its rotation is baked in, and the .pl says N (top) or FN
  (bottom). Cypress's orientations are relative to that: W in its output means a quarter turn from the board's;
- a pin's offset is from the part's box centre.

Differences from that converter:
- y is flipped (Bookshelf y up, KiCad y down), so the files are the board as seen from the top, not its mirror image;
- a bottom-side part's x offsets are negated, because Cypress mirrors FN parts' offsets in x when it reads them. Its
  converter writes the board's offsets as they are, which puts a bottom part's pins mirrored;
- names are kept, not anonymized, and ground nets are left out by pattern, as both its converter and edaloop's critic
  do: the pours connect them.

Net classes: rf is the chain spec's nets (edaloop's chains YAML), clock any net matching the clock pattern, ground the
nets left out, and signal the rest. Each class has a weight for the .wts file; a weight above 1 pulls that class's
nets shorter in Cypress's wirelength term.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import kicad
from .bookshelf import UNIT_MM

CLOCK_PATTERN = r"(?i)(clk|clock|xtal|xo\b|osc|sck|scl\b|mclk|refclk)"
GROUND_PATTERN = r"(?i)^(gnd|agnd|dgnd|pgnd|gnda|gndd|earth|vss)\w*$"
DEFAULT_WEIGHTS = {"rf": 4.0, "clock": 2.0, "signal": 1.0}


@dataclass
class Classes:
    rf: set[str] = field(default_factory=set)
    clock_pattern: str = CLOCK_PATTERN
    ground_pattern: str = GROUND_PATTERN
    clock: set[str] = field(default_factory=set)    # named outright, as well as by pattern
    weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    chains: list[dict] = field(default_factory=list)   # the chain spec's hops: {net, entry, exit} as REF.PIN
    width_mm: float = 0.3                             # RF line width, from the chain spec
    net_width_mm: dict[str, float] = field(default_factory=dict)

    def of(self, net: str) -> str:
        if net in self.rf:
            return "rf"
        if re.search(self.ground_pattern, net):
            return "ground"
        if net in self.clock or re.search(self.clock_pattern, net):
            return "clock"
        return "signal"


def load_classes(chains: Path | None = None, spec: Path | None = None) -> Classes:
    """Classes from a chain spec (its nets are rf) and an optional classes YAML:

        rf: [NET, ...]            # added to the chain spec's
        clock: [NET, ...]         # clocks by name, as well as by pattern
        clock_pattern: REGEX
        ground_pattern: REGEX
        weights: {rf: 4, clock: 2, signal: 1}
    """
    c = Classes()
    if chains:
        doc = yaml.safe_load(Path(chains).read_text()) or {}
        c.chains = [{k: str(v) for k, v in ch.items()} for ch in doc.get("chains", [])]
        c.rf |= {ch["net"] for ch in c.chains}
        c.width_mm = float(doc.get("width_mm", c.width_mm))
        c.net_width_mm = {str(k): float(v) for k, v in (doc.get("net_width_mm") or {}).items()}
    if spec:
        doc = yaml.safe_load(Path(spec).read_text()) or {}
        c.rf |= set(map(str, doc.get("rf", [])))
        c.clock |= set(map(str, doc.get("clock", [])))
        c.clock_pattern = doc.get("clock_pattern", c.clock_pattern)
        c.ground_pattern = doc.get("ground_pattern", c.ground_pattern)
        c.weights.update({k: float(v) for k, v in (doc.get("weights") or {}).items()})
    return c


def export(board_path: Path, out_dir: Path, name: str | None = None, classes: Classes | None = None,
           fixed: str | None = None, segments: bool = False, clearance_mm: float = 0.2, escape_width_mm: float = 0.15,
           min_ic_pads: int = 6, max_escape_parts: int = 2) -> dict:
    """Write the Bookshelf files. `fixed` is a regex of references to hold still, as well as locked footprints and
    parts with no connected pads. Returns the summary written to <name>.classes.json.

    With `segments`, it also writes <name>.segments.json for Cypress's pin-clearance term, and gives every pad its own
    one-pin net, PAD<k>, so each is a pin Cypress keeps (it keeps only one pin per part on a net, and ground nets are
    left out). The segments are each RF hop, from the chain spec's entry pad to its exit pad, and each IC escape: an
    IC's (min_ic_pads or more pads) pin to the pad of each other part on its net, where at most max_escape_parts other
    parts are on it. A segment's clearance is clearance_mm plus half its width plus each pad's smaller half-size."""
    board = kicad.read(board_path)
    classes = classes or Classes()
    name = name or Path(board_path).stem
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if board.outline is None:
        raise ValueError(f"{board_path} has no Edge.Cuts outline")
    bx0, by0, bx1, by1 = board.outline
    u = 1.0 / UNIT_MM

    def X(x):           # board x to Bookshelf units
        return (x - bx0) * u

    def Y(y):           # board y (down) to Bookshelf units (up)
        return (by1 - y) * u

    net_name, part_name = Names(), Names()
    nodes, pins_of = [], {}
    for part in board.parts:
        if not part.pads and not part.courtyard:
            continue                                     # logos and text: nothing to place
        x0, y0, x1, y1 = part.box()
        w, h = math.ceil((x1 - x0) * u), math.ceil((y1 - y0) * u)
        cx, cy = (X(x0) + X(x1)) / 2, (Y(y0) + Y(y1)) / 2
        wired = any(p.net and classes.of(p.net) != "ground" for p in part.pads)
        hold = part.locked or not wired or bool(fixed and re.search(fixed, part.ref))
        nodes.append({"ref": part_name(part.ref), "kicad_ref": part.ref, "w": w, "h": h,
                      "x": round(cx - w / 2), "y": round(cy - h / 2), "side": part.side, "fixed": hold})
        for p in part.pads:
            dx, dy = X(p.x) - cx, Y(p.y) - cy
            if part.side == "bottom":
                dx = -dx                                 # Cypress mirrors FN offsets in x on reading
            pins_of[id(p)] = (dx, dy)                    # by pad object: pad numbers can repeat within a part
    kept = {n["kicad_ref"] for n in nodes}
    pad_id = {}
    for part in board.parts:
        if part.ref in kept:
            for p in part.pads:
                pad_id[id(p)] = (f"PAD{len(pad_id)}", part.ref, p)

    nets = {}
    for net, pads in board.nets.items():
        cls = classes.of(net)
        members = [(ref, pad) for ref, pad in pads if ref in kept]
        if cls == "ground" or len({ref for ref, _ in members}) < 2:
            continue
        nets[net] = (cls, members)

    def header(kind):
        return f"UCLA {kind} 1.0\n# {name}.{kind} written by edaroute export from {Path(board_path).name}\n\n"

    terminals = sum(n["fixed"] for n in nodes)
    lines = [header("nodes"), f"NumNodes : {len(nodes)}\nNumTerminals : {terminals}\n"]
    lines += [f"{n['ref']} {n['w']} {n['h']}{' terminal' if n['fixed'] else ''}\n" for n in nodes]
    (out / f"{name}.nodes").write_text("".join(lines))

    obstacles = list(pad_id.values()) if segments else []
    npins = sum(len(m) for _, m in nets.values()) + len(obstacles)
    lines = [header("nets"), f"NumNets : {len(nets) + len(obstacles)}\nNumPins : {npins}\n\n"]
    for net, (_, members) in nets.items():
        lines.append(f"NetDegree : {len(members)} {net_name(net)}\n")
        for ref, pad in members:
            dx, dy = pins_of[id(pad)]
            lines.append(f"\t{part_name(ref)} I : {dx:.3f} {dy:.3f}\n")
    for pid, ref, pad in obstacles:                      # one-pin nets: Cypress ignores them for wirelength
        dx, dy = pins_of[id(pad)]
        lines.append(f"NetDegree : 1 {pid}\n\t{part_name(ref)} I : {dx:.3f} {dy:.3f}\n")
    (out / f"{name}.nets").write_text("".join(lines))

    lines = [header("pl")]
    lines += [f"{n['ref']} {n['x']} {n['y']} : {'N' if n['side'] == 'top' else 'FN'}{' /FIXED' if n['fixed'] else ''}\n" for n in nodes]
    (out / f"{name}.pl").write_text("".join(lines))

    W, H = math.ceil((bx1 - bx0) * u), math.ceil((by1 - by0) * u)
    lines = [header("scl"), f"NumRows : {H}\n\n"]
    for r in range(H):
        lines.append(f"CoreRow Horizontal\n    Coordinate   : {r}\n    Height       : 1\n    Sitewidth    : 1\n"
                     f"    Sitespacing  : 1\n    Siteorient   : {r % 2}\n    Sitesymmetry : 1\n"
                     f"    SubrowOrigin : 0  NumSites : {W}\nEnd\n")
    (out / f"{name}.scl").write_text("".join(lines))

    lines = [header("wts")]
    lines += [f"{net_name(net)} {classes.weights.get(cls, 1.0):g}\n" for net, (cls, _) in nets.items()]
    (out / f"{name}.wts").write_text("".join(lines))

    (out / f"{name}.aux").write_text(f"RowBasedPlacement : {name}.nodes {name}.nets {name}.wts {name}.pl {name}.scl\n")

    if segments:
        _write_segments(out / f"{name}.segments.json", board, classes, nets, pad_id, net_name, part_name, kept, u,
                        clearance_mm, escape_width_mm, min_ic_pads, max_escape_parts)

    by_class: dict[str, list[str]] = {}
    for net in board.nets:
        by_class.setdefault(classes.of(net) if net in nets or classes.of(net) == "ground" else "unconnected", []).append(net)
    summary = {
        "board": str(board_path), "unit_mm": UNIT_MM, "origin_mm": [bx0, by1], "y_up": True,
        "orientation": "rotation baked into each node; Cypress's N/W/S/E is relative to the board's placement",
        "parts": len(nodes), "fixed": sorted(n["kicad_ref"] for n in nodes if n["fixed"]),
        "renamed": {"nets": net_name.changed, "parts": part_name.changed},   # Bookshelf name -> KiCad name
        "weights": classes.weights,
        "classes": {k: sorted(v) for k, v in sorted(by_class.items())},
        "net_class": {net_name(net): cls for net, (cls, _) in nets.items()},   # by Bookshelf name
    }
    (out / f"{name}.classes.json").write_text(json.dumps(summary, indent=1))
    return summary


# The Bookshelf lexer's keywords, matched without regard to case (Limbo's BookshelfScanner.ll). A net or part with one
# of these names stops the parser: the combiner's I2C clock, SCL, is the file type ".scl".
KEYWORDS = {k.lower() for k in """NumNets NumPins NumNodes NumTerminals NumNonRectangularNodes NumRows CoreRow Horizontal
    Vertical Coordinate Height Sitewidth Sitespacing Siteorient Sitesymmetry SubrowOrigin NumSites End terminal_NI
    terminal UCLA NetDegree scl nodes nets pl wts shapes route aux FIXED FIXED_NI PLACED UNPLACED O I B N S W E FN FS FW
    FE Grid VerticalCapacity HorizontalCapacity MinWireWidth MinWireSpacing ViaSpacing GridOrigin TileSize
    BlockagePorosity NumNiTerminals NumBlockageNodes""".split()}  # noqa: SIM905


class Names:
    """Bookshelf-safe names, unique, with a record of the ones that changed."""

    def __init__(self):
        self.used: set[str] = set()
        self.changed: dict[str, str] = {}       # Bookshelf name -> KiCad name
        self.of: dict[str, str] = {}            # KiCad name -> Bookshelf name

    def __call__(self, name: str) -> str:
        if name in self.of:
            return self.of[name]
        safe = re.sub(r"[\s()]+", "_", name) or "unnamed"
        while safe.lower() in KEYWORDS or safe.lstrip("/").lower() in KEYWORDS or safe in self.used:
            safe += "_"
        self.used.add(safe)
        self.of[name] = safe
        if safe != name:
            self.changed[safe] = name
        return safe


def _write_segments(path, board, classes, nets, pad_id, net_name, part_name, kept, u, clearance_mm, escape_width_mm,
                    min_ic_pads, max_escape_parts, stub_mm=0.6):
    by_object = {id(p): (pid, ref) for pid, ref, p in pad_id.values()}
    pads_of = {part.ref: part.pads for part in board.parts if part.ref in kept}
    side = {part.ref: part.side for part in board.parts}
    ics = {part.ref for part in board.parts if part.ref in kept and len(part.pads) >= min_ic_pads}
    obstacles = {pid: {"part": part_name(ref), "net": net_name(p.net) if p.net in nets else "", "side": side[ref],
                       "r": round(min(p.hx, p.hy) * u, 3)} for pid, ref, p in pad_id.values()}

    def ends(a, b):      # a segment end on an IC starts a stub out from the IC's centre (see segment_clearance.py)
        return {"ext_a": by_object[id(a)][1] in ics, "ext_b": by_object[id(b)][1] in ics}
    segs, missing = [], []

    def find(spec):
        ref, _, num = spec.rpartition(".")
        return next((p for p in pads_of.get(ref, []) if p.number == num), None)

    for hop in classes.chains:
        a, b = find(hop["entry"]), find(hop["exit"])
        if a is None or b is None:
            missing.append(hop)
            continue
        w = classes.net_width_mm.get(hop["net"], classes.width_mm)
        segs.append({"a": by_object[id(a)][0], "b": by_object[id(b)][0], "net": net_name(hop["net"]), "kind": "rf",
                     "clearance": round((clearance_mm + w / 2) * u, 3), **ends(a, b)})
    for part in board.parts:
        if part.ref not in kept or len(part.pads) < min_ic_pads:
            continue
        for p in part.pads:
            if p.net not in nets or nets[p.net][0] == "rf":
                continue
            others = {}
            for ref, q in nets[p.net][1]:
                if ref != part.ref:
                    others.setdefault(ref, []).append(q)
            if not 1 <= len(others) <= max_escape_parts:
                continue
            for qs in others.values():
                q = min(qs, key=lambda q: math.hypot(q.x - p.x, q.y - p.y))
                segs.append({"a": by_object[id(p)][0], "b": by_object[id(q)][0], "net": net_name(p.net),
                             "kind": "escape", "clearance": round((clearance_mm + escape_width_mm / 2) * u, 3), **ends(p, q)})
    crossing = sorted({sg["net"] for sg in segs} | {net_name(n) for n, (cls, _) in nets.items() if cls in ("rf", "clock")})
    Path(path).write_text(json.dumps({"unit_mm": UNIT_MM, "stub": round(stub_mm * u, 3), "segments": segs, "obstacles": obstacles,
                                      "crossing_nets": crossing, "missing_hops": missing}, indent=1))
