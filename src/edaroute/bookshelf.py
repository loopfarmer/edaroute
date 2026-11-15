"""Read a placement in UCLA Bookshelf format, as Cypress's PCB benchmarks ship it: .aux, .nodes, .nets, .pl, .scl.

Coordinates stay in the file's own integer units. Cypress's converter writes a 0402 as 5 x 10, so a unit looks like 0.1 mm,
but nothing in the files says so: `UNIT_MM` is that reading, marked as an assumption wherever it's used.

Bookshelf conventions: a node's .pl position is its lower-left corner; a pin's offset in .nets is from the node's centre,
in the node's unrotated frame. Orientations N, S, E, W and their flipped forms F* turn the offset.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

UNIT_MM = 0.1   # ASSUMED from part sizes (an 0402 is 5 x 10 units); the files don't state it


@dataclass
class Node:
    name: str
    w: float
    h: float
    x: float = 0.0          # lower-left, from .pl
    y: float = 0.0
    orient: str = "N"
    fixed: bool = False
    terminal: bool = False

    @property
    def centre(self) -> tuple[float, float]:
        w, h = (self.h, self.w) if self.orient.lstrip("F") in ("E", "W") else (self.w, self.h)
        return (self.x + w / 2, self.y + h / 2)


@dataclass
class Pin:
    node: str
    dx: float
    dy: float


@dataclass
class Net:
    name: str
    pins: list[Pin] = field(default_factory=list)


@dataclass
class Design:
    name: str
    nodes: dict[str, Node]
    nets: list[Net]
    rows: int = 0

    def pin_xy(self, pin: Pin) -> tuple[float, float]:
        """A pin's absolute position, its offset turned with the node's orientation."""
        n = self.nodes[pin.node]
        cx, cy = n.centre
        dx, dy = pin.dx, pin.dy
        o = n.orient
        if o.startswith("F"):           # flipped about the vertical axis first
            dx, o = -dx, o[1:] or "N"
        dx, dy = {"N": (dx, dy), "S": (-dx, -dy), "E": (dy, -dx), "W": (-dy, dx)}.get(o, (dx, dy))
        return (cx + dx, cy + dy)

    def bbox(self) -> tuple[float, float, float, float]:
        xs = [v for n in self.nodes.values() for v in (n.x, n.x + max(n.w, n.h))]
        ys = [v for n in self.nodes.values() for v in (n.y, n.y + max(n.w, n.h))]
        return (min(xs), min(ys), max(xs), max(ys))


def _lines(path: Path):
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if line and not line.startswith("UCLA"):
            yield line


def read(aux: Path, pl: Path | None = None) -> Design:
    """Read a design from its .aux file, placed as its own .pl says or as `pl` does (such as a placer's output)."""
    aux = Path(aux)
    files = aux.read_text().split(":", 1)[1].split()
    by_ext = {Path(f).suffix: aux.parent / f for f in files}
    nodes: dict[str, Node] = {}
    for line in _lines(by_ext[".nodes"]):
        if ":" in line and line.split(":")[0].strip() in ("NumNodes", "NumTerminals"):
            continue
        parts = line.split()
        nodes[parts[0]] = Node(parts[0], float(parts[1]), float(parts[2]), terminal=len(parts) > 3 and parts[3].startswith("terminal"))
    nets: list[Net] = []
    for line in _lines(by_ext[".nets"]):
        if line.startswith(("NumNets", "NumPins")):
            continue
        if line.startswith("NetDegree"):
            head = line.split(":", 1)[1].split()
            nets.append(Net(head[1] if len(head) > 1 else f"net{len(nets)}"))
            continue
        name, rest = line.split(None, 1)
        offs = rest.split(":", 1)[1].split() if ":" in rest else ["0", "0"]
        nets[-1].pins.append(Pin(name, float(offs[0]), float(offs[1])))
    for line in _lines(Path(pl) if pl else by_ext[".pl"]):
        parts = line.replace(":", " ").split()
        if parts[0] in nodes:
            n = nodes[parts[0]]
            n.x, n.y = float(parts[1]), float(parts[2])
            n.orient = parts[3] if len(parts) > 3 else "N"
            n.fixed = "/FIXED" in line
    rows = 0
    if ".scl" in by_ext:
        for line in _lines(by_ext[".scl"]):
            if line.startswith("NumRows"):
                rows = int(line.split(":")[1])
    return Design(aux.stem, nodes, nets, rows)
