"""The KiCad export: pins land where KiCad puts them, on both sides and at any rotation, and nets get their classes."""
import json
import math

from edaroute import bookshelf, export, kicad
from edaroute.bookshelf import UNIT_MM

BOARD = """(kicad_pcb (version 20260206) (generator "pcbnew")
  (net "RF1") (net "SCL") (net "GND") (net "N3")
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts"))
  (footprint "Pkg:QFN" (layer "F.Cu") (at 10 10 90)
    (property "Reference" "U1")
    (fp_rect (start -2 -2) (end 2 2) (layer "F.CrtYd"))
    (pad "1" smd rect (at -1.5 -0.5 90) (size 0.6 0.3) (layers "F.Cu") (net "RF1"))
    (pad "2" smd rect (at -1.5 0.5 90) (size 0.6 0.3) (layers "F.Cu") (net "SCL"))
    (pad "3" smd rect (at 1.5 0.5 90) (size 0.6 0.3) (layers "F.Cu") (net "GND"))
    (pad "4" smd rect (at 1.0 -1.5 90) (size 0.6 0.3) (layers "F.Cu") (net "N3")))
  (footprint "Pkg:R0402" (layer "B.Cu") (at 25 18 30)
    (property "Reference" "R1")
    (fp_line (start -1 -0.5) (end 1 -0.5) (layer "B.CrtYd"))
    (fp_line (start -1 0.5) (end 1 0.5) (layer "B.CrtYd"))
    (pad "1" smd rect (at -0.5 0 30) (size 0.5 0.5) (layers "B.Cu") (net "RF1"))
    (pad "2" smd rect (at 0.5 0 30) (size 0.5 0.5) (layers "B.Cu") (net "SCL")))
  (footprint "Conn:SMA" (layer "F.Cu") (at 35 5 0) (locked yes)
    (property "Reference" "J1")
    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "N3"))
    (pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu") (net "RF1")))
)
"""


def _export(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(BOARD)
    (tmp_path / "chains.yaml").write_text("chains:\n  - {net: RF1, entry: J1.2, exit: U1.1}\n")
    classes = export.load_classes(tmp_path / "chains.yaml")
    s = export.export(tmp_path / "b.kicad_pcb", tmp_path / "out", "b", classes)
    return s, bookshelf.read(tmp_path / "out" / "b.aux")


def test_pins_land_on_their_pads(tmp_path):
    s, d = _export(tmp_path)
    board = kicad.read(tmp_path / "b.kicad_pcb")
    x0, ytop = s["origin_mm"]
    pads = {(p.ref, q.net): (q.x - x0, ytop - q.y) for p in board.parts for q in p.pads}
    renamed = s["renamed"]["nets"]
    checked = 0
    for net in d.nets:
        for pin in net.pins:
            x, y = d.pin_xy(pin)
            want = pads[(pin.node, renamed.get(net.name, net.name))]
            assert math.dist((x * UNIT_MM, y * UNIT_MM), want) < 0.08     # positions round to 0.1 mm units
            checked += 1
    assert checked == 7                                                    # RF1 3, SCL 2, N3 2; GND left out


def test_classes_weights_and_names(tmp_path):
    s, d = _export(tmp_path)
    assert s["net_class"] == {"RF1": "rf", "SCL_": "clock", "N3": "signal"}
    assert s["renamed"]["nets"] == {"SCL_": "SCL"}                         # "scl" is a Bookshelf keyword
    assert s["classes"]["ground"] == ["GND"]
    wts = dict(line.split() for line in (tmp_path / "out" / "b.wts").read_text().splitlines()[3:])
    assert wts == {"RF1": "4", "SCL_": "2", "N3": "1"}
    assert s["fixed"] == ["J1"] and "/FIXED" in (tmp_path / "out" / "b.pl").read_text().split("J1 ")[1].splitlines()[0]
    assert d.nodes["R1"].orient == "FN" and d.nodes["U1"].orient == "N"
    aux = (tmp_path / "out" / "b.aux").read_text()
    assert "b.wts" in aux and json.loads((tmp_path / "out" / "b.classes.json").read_text())["parts"] == 3


def test_import_puts_pads_where_the_placement_puts_pins(tmp_path):
    from edaroute import importer
    _, d = _export(tmp_path)
    out = tmp_path / "out"
    # move and turn U1 a quarter turn (W) and R1, on the bottom, a half turn (FS); J1 is fixed and stays
    lines = []
    for n in d.nodes.values():
        x, y, o = n.x, n.y, n.orient
        if n.name == "U1":
            x, y, o = x + 50, y + 20, "W"
        if n.name == "R1":
            x, y, o = x - 30, y + 10, "FS"
        lines.append(f"{n.name} {x:g} {y:g} : {o}{' /FIXED' if n.fixed else ''}")
    (out / "moved.pl").write_text("UCLA pl 1.0\n\n" + "\n".join(lines) + "\n")
    r = importer.apply(tmp_path / "b.kicad_pcb", out / "moved.pl", out / "b.classes.json", tmp_path / "moved.kicad_pcb")
    assert (r["moved"], r["turned"]) == (2, 2)
    assert importer.check(tmp_path / "moved.kicad_pcb", out / "moved.pl", out / "b.classes.json") < 0.08
    parts = {p.ref: p for p in kicad.read(tmp_path / "moved.kicad_pcb").parts}
    assert parts["U1"].rotation == 180 and parts["R1"].rotation == 210 and (parts["J1"].x, parts["J1"].y) == (35, 5)
    assert {p.angle for p in parts["U1"].pads} == {180.0}               # pad angles are absolute, so they turn too


def test_import_of_the_own_placement_changes_nothing(tmp_path):
    from edaroute import importer
    _export(tmp_path)
    out = tmp_path / "out"
    importer.apply(tmp_path / "b.kicad_pcb", out / "b.pl", out / "b.classes.json", tmp_path / "same.kicad_pcb", strip_routing=False)
    assert importer.check(tmp_path / "same.kicad_pcb", out / "b.pl", out / "b.classes.json") < 0.08
    assert (tmp_path / "same.kicad_pcb").read_text() == (tmp_path / "b.kicad_pcb").read_text()


def test_segments_for_the_clearance_term(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(BOARD)
    (tmp_path / "chains.yaml").write_text("width_mm: 0.4\nchains:\n  - {net: RF1, entry: J1.2, exit: U1.1}\n")
    export.export(tmp_path / "b.kicad_pcb", tmp_path / "out", "b", export.load_classes(tmp_path / "chains.yaml"),
                  segments=True, min_ic_pads=4)
    doc = json.loads((tmp_path / "out" / "b.segments.json").read_text())
    assert len(doc["obstacles"]) == 8                                   # every pad, ground included
    kinds = sorted((s["kind"], doc["obstacles"][s["a"]]["part"], doc["obstacles"][s["b"]]["part"]) for s in doc["segments"])
    # the RF hop J1 -> U1, and U1's escapes: SCL to R1 and N3 to J1 (RF1 is the hop's, GND is left out)
    assert kinds == [("escape", "U1", "J1"), ("escape", "U1", "R1"), ("rf", "J1", "U1")]
    rf = next(s for s in doc["segments"] if s["kind"] == "rf")
    assert rf["clearance"] == 4.0 and rf["ext_b"] and not rf["ext_a"]   # (0.2 + 0.4/2) mm; U1 is an IC, J1 isn't
    nets = (tmp_path / "out" / "b.nets").read_text()
    assert nets.count("NetDegree : 1 PAD") == 8 and "SCL_" in doc["crossing_nets"]
