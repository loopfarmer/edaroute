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
        c.rf |= {str(ch["net"]) for ch in doc.get("chains", [])}
    if spec:
        doc = yaml.safe_load(Path(spec).read_text()) or {}
        c.rf |= set(map(str, doc.get("rf", [])))
        c.clock |= set(map(str, doc.get("clock", [])))
        c.clock_pattern = doc.get("clock_pattern", c.clock_pattern)
        c.ground_pattern = doc.get("ground_pattern", c.ground_pattern)
        c.weights.update({k: float(v) for k, v in (doc.get("weights") or {}).items()})
    return c


def export(board_path: Path, out_dir: Path, name: str | None = None, classes: Classes | None = None,
           fixed: str | None = None) -> dict:
    """Write the Bookshelf files. `fixed` is a regex of references to hold still, as well as locked footprints and
    parts with no connected pads. Returns the summary written to <name>.classes.json."""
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

    npins = sum(len(m) for _, m in nets.values())
    lines = [header("nets"), f"NumNets : {len(nets)}\nNumPins : {npins}\n\n"]
    for net, (_, members) in nets.items():
        lines.append(f"NetDegree : {len(members)} {net_name(net)}\n")
        for ref, pad in members:
            dx, dy = pins_of[id(pad)]
            lines.append(f"\t{part_name(ref)} I : {dx:.3f} {dy:.3f}\n")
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
