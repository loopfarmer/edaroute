"""Write a Bookshelf placement (Cypress's .gp.pl) back into the KiCad board it was exported from.

Each moved part's footprint gets a new origin and rotation; nothing else in the file changes. Optionally the board's
routing is removed (tracks, vias and zone fills), since it no longer fits the parts.

The mapping inverts `export`:
- the .pl gives the lower-left corner of the part's box as turned, in 0.1 mm units, y up from the outline's corner;
- its orientation is a quarter turn k from the board's own placement (N, W, S, E; F on the bottom side). Viewed from
  the top, a part turns counter-clockwise by k * 90 degrees on either side, as Cypress's pin model turns it;
- the box's centre stays the part's centre, and the footprint origin turns with the part about it.

KiCad stores each pad's and property's angle absolute, the footprint's rotation included (edaloop's finding), so a
turned footprint's pads and properties get the same angle added. Their positions are local and stay.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from . import bookshelf, kicad
from .bookshelf import UNIT_MM

QUARTER = {"N": 0, "W": 1, "S": 2, "E": 3}


def spans(s: str, i: int = 0):
    """Parse one S-expression from s[i:], returning (node, end) where node = (tag, start, end, children)."""
    n = len(s)
    while s[i] in " \t\r\n":
        i += 1
    if s[i] != "(":
        raise ValueError(f"expected ( at {i}")
    start, i, children, tag = i, i + 1, [], None
    while True:
        while s[i] in " \t\r\n":
            i += 1
        c = s[i]
        if c == ")":
            return (tag, start, i + 1, children), i + 1
        if c == "(":
            child, i = spans(s, i)
            children.append(child)
        elif c == '"':
            i += 1
            while s[i] != '"':
                i += 2 if s[i] == "\\" else 1
            i += 1
        else:
            j = i
            while j < n and s[j] not in ' \t\r\n()"':
                j += 1
            if tag is None:
                tag = s[i:j]
            i = j


def _atoms(s: str, node) -> list[str]:
    """The bare atoms of a node like (at 1 2 90): its text between the tag and the close paren, split."""
    _, a, b, children = node
    body = s[a + 1:b - 1]
    return body.split()[1:] if not children else []


def _fmt(v: float) -> str:
    t = f"{v:.6f}".rstrip("0").rstrip(".")
    return "0" if t in ("-0", "") else t


def apply(board_path: Path, pl_path: Path, classes_json: Path, out_path: Path, strip_routing: bool = True) -> dict:
    """Write `out_path`: the board with each part where `pl_path` puts it. Returns a summary."""
    summary = json.loads(Path(classes_json).read_text())
    x0, ytop = summary["origin_mm"]
    renamed = summary.get("renamed", {}).get("parts", {})
    aux = Path(classes_json).with_name(Path(classes_json).name.replace(".classes.json", ".aux"))
    placed = bookshelf.read(aux, pl_path)
    targets = {}
    for part in kicad.read(board_path).parts:
        name = next((b for b, k in renamed.items() if k == part.ref), part.ref)
        node = placed.nodes.get(name)
        if node is None or node.fixed:
            continue
        assert node.orient.startswith("F") == (part.side == "bottom"), f"{part.ref}: the placement changed its side"
        k = QUARTER[node.orient.lstrip("F")]
        w, h = (node.h, node.w) if k % 2 else (node.w, node.h)
        targets[part.ref] = (x0 + (node.x + w / 2) * UNIT_MM, ytop - (node.y + h / 2) * UNIT_MM, k)
    return place_parts(board_path, out_path, targets, strip_routing, tolerance=0.75 * UNIT_MM)


def place_parts(board_path: Path, out_path: Path, targets: dict, strip_routing: bool = True, tolerance: float = 1e-6,
                strip_fills: bool = False) -> dict:
    """Write `out_path`: the board with each part in `targets` (REF -> (cx, cy, k)) moved so its outline's centre is at
    (cx, cy) mm and turned k quarter turns counter-clockwise, seen from the top, about that centre. A part not turned
    and within `tolerance` mm of where it was is left alone. Nothing else in the file changes, except the routing,
    removed with `strip_routing`, or only the zone fills (the zone outlines stay), removed with `strip_fills`."""
    text = Path(board_path).read_text()
    board = kicad.read(board_path)
    root, _ = spans(text)
    edits: list[tuple[int, int, str]] = []
    moved = turned = 0
    fps = [c for c in root[3] if c[0] == "footprint"]
    for fp, part in zip(fps, board.parts):        # kicad.read lists footprints in file order, refs deduplicated alike
        if part.ref not in targets:
            continue
        tgt = targets[part.ref]
        cx, cy, k = tgt[0], tgt[1], tgt[2]
        flipped = bool(tgt[3]) if len(tgt) > 3 else False
        k %= 4
        theta = 90.0 * k
        bx0, by0, bx1, by1 = part.box()
        c0x, c0y = (bx0 + bx1) / 2, (by0 + by1) / 2
        # the footprint origin turns with the part about its centre: counter-clockwise seen from the top, y down
        t = math.radians(theta)
        dx, dy = part.x - c0x, (-part.y + 2 * c0y if flipped else part.y) - c0y
        nx = cx + dx * math.cos(t) + dy * math.sin(t)
        ny = cy - dx * math.sin(t) + dy * math.cos(t)
        rot = (part.rotation + theta) % 360
        if not flipped and k == 0 and math.hypot(nx - part.x, ny - part.y) < tolerance:
            continue
        moved += 1
        turned += k != 0
        edits += _pose_edits(fp, nx, ny, rot)
        if flipped:
            lyr_node = next((c for c in fp[3] if c[0] == "layer"), None)
            if lyr_node is not None:
                orig_lyr = text[lyr_node[1]:lyr_node[2]]
                swapped = orig_lyr.replace('"F.', '"__B_TMP__.').replace('"B.', '"F.').replace('"__B_TMP__.', '"B.')
                edits.append((lyr_node[1], lyr_node[2], swapped))
            for child in fp[3]:
                if child[0] == "pad":
                    p_lyrs = next((c for c in child[3] if c[0] == "layers"), None)
                    if p_lyrs is not None:
                        s_lyr = text[p_lyrs[1]:p_lyrs[2]]
                        edits.append((p_lyrs[1], p_lyrs[2], s_lyr.replace('"F.', '"__B_TMP__.').replace('"B.', '"F.').replace('"__B_TMP__.', '"B.')))
                    pat = next((c for c in child[3] if c[0] == "at"), None)
                    if pat is not None and not k:
                        a = _atoms(text, pat)
                        ang_part = f" {a[2]}" if len(a) > 2 else ""
                        edits.append((pat[1], pat[2], f"(at {a[0]} {_fmt(-float(a[1]))}{ang_part})"))
        if k:
            for child in fp[3]:
                if child[0] in ("pad", "property", "fp_text"):
                    cat = next((c for c in child[3] if c[0] == "at"), None)
                    if cat is not None:
                        a = _atoms(text, cat)
                        ang = (float(a[2]) if len(a) > 2 else 0.0) + theta
                        edits.append((cat[1], cat[2], f"(at {a[0]} {a[1]} {_fmt(ang % 360)})"))
                        continue
                    tr = next((c for c in child[3] if c[0] == "transform"), None)
                    if tr is not None:
                        turn = next((c for c in tr[3] if c[0] == "rotate"), None)
                        if turn is not None:
                            ta = _atoms(text, turn)
                            ang = (float(ta[0]) if ta else 0.0) + theta
                            edits.append((turn[1], turn[2], f"(rotate {_fmt(ang % 360)})"))
    stripped = {"segment": 0, "arc": 0, "via": 0, "filled_polygon": 0}
    if strip_routing or strip_fills:
        for child in root[3]:
            if child[0] in ("segment", "arc", "via") and strip_routing:
                edits.append(_whole_line(text, child[1], child[2]))
                stripped[child[0]] += 1
            elif child[0] == "zone":
                for z in child[3]:
                    if z[0] == "filled_polygon":
                        edits.append(_whole_line(text, z[1], z[2]))
                        stripped["filled_polygon"] += 1
    out = text
    for a, b, new in sorted(edits, reverse=True):
        out = out[:a] + new + out[b:]
    Path(out_path).write_text(out)
    return {"moved": moved, "turned": turned, "stripped": stripped, "out": str(out_path)}


def _pose_edits(fp, x: float, y: float, rot: float) -> list[tuple[int, int, str]]:
    """The edits that give a footprint a new origin and rotation, in the form its file already uses: (at ...) up to
    KiCad 10, and the (translate ...) and (rotate ...) of KiCad 11's (transform ...). kicad.pose has already refused a
    transform it can't read, so the one here has only those and a unit scale."""
    at = next((c for c in fp[3] if c[0] == "at"), None)
    if at is not None:
        return [(at[1], at[2], f"(at {_fmt(x)} {_fmt(y)}{'' if rot == 0 else ' ' + _fmt(rot)})")]
    tr = next(c for c in fp[3] if c[0] == "transform")
    move = next((c for c in tr[3] if c[0] == "translate"), None)
    turn = next((c for c in tr[3] if c[0] == "rotate"), None)
    if move is None or turn is None:
        # KiCad writes both; one left out would mean adding a node, which this file-preserving writer doesn't do.
        raise ValueError("a footprint transform without both (translate ...) and (rotate ...)")
    return [(move[1], move[2], f"(translate {_fmt(x)} {_fmt(y)})"), (turn[1], turn[2], f"(rotate {_fmt(rot)})")]


def _whole_line(s: str, a: int, b: int) -> tuple[int, int, str]:
    """Delete s[a:b] with the indentation and newline around it."""
    la = s.rfind("\n", 0, a)
    if la != -1 and not s[la + 1:a].strip():
        a = la
    return a, b, ""


def check(board_out: Path, pl_path: Path, classes_json: Path) -> float:
    """The largest distance, in mm, between a pad of the written board and where the placement puts that pin."""
    summary = json.loads(Path(classes_json).read_text())
    x0, ytop = summary["origin_mm"]
    renamed = summary.get("renamed", {})
    aux = Path(classes_json).with_name(Path(classes_json).name.replace(".classes.json", ".aux"))
    placed = bookshelf.read(aux, pl_path)
    parts = {p.ref: p for p in kicad.read(board_out).parts}
    worst = 0.0
    real = summary.get("net_class", {})
    for net in placed.nets:
        kicad_net = renamed.get("nets", {}).get(net.name, net.name)
        for pin in net.pins:
            ref = renamed.get("parts", {}).get(pin.node, pin.node)
            x, y = placed.pin_xy(pin)
            px, py = x0 + x * UNIT_MM, ytop - y * UNIT_MM
            # an export --segments obstacle net (PAD<k>) is one pad of any net, ground included: match any of the part's
            pads = [q for q in parts[ref].pads if net.name not in real or q.net == kicad_net]
            worst = max(worst, min(math.hypot(q.x - px, q.y - py) for q in pads))
    return worst

