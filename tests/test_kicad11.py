"""KiCad 11 writes a footprint's place as (transform (translate x y) (rotate a) (scale 1 1)), not (at x y a)."""
import math
import re

import pytest

from edaroute import importer, kicad

from .test_export import BOARD


def _as_kicad_11(text):
    """BOARD as KiCad 11 saves it: each footprint's own (at ...) as a transform, pads and properties unchanged."""
    def transform(m):
        x, y, a = m.group(2), m.group(3), m.group(4) or "0"
        return f"{m.group(1)}(transform (translate {x} {y}) (rotate {a}) (scale 1 1))"
    return re.sub(r'(\(footprint "[^"]+" \(layer "[^"]+"\) )\(at (\S+) (\S+?)(?: (\S+?))?\)', transform, text)


def test_a_kicad_11_board_reads_as_the_kicad_10_one(tmp_path):
    (tmp_path / "a.kicad_pcb").write_text(BOARD)
    (tmp_path / "b.kicad_pcb").write_text(_as_kicad_11(BOARD))
    assert "(transform" in (tmp_path / "b.kicad_pcb").read_text()
    old, new = kicad.read(tmp_path / "a.kicad_pcb"), kicad.read(tmp_path / "b.kicad_pcb")
    assert [(p.ref, p.side, p.x, p.y, p.rotation, [(q.x, q.y) for q in p.pads], p.courtyard) for p in old.parts] == \
           [(p.ref, p.side, p.x, p.y, p.rotation, [(q.x, q.y) for q in p.pads], p.courtyard) for p in new.parts]


def test_a_move_on_a_kicad_11_board_lands_as_on_kicad_10_and_keeps_its_form(tmp_path):
    (tmp_path / "a.kicad_pcb").write_text(BOARD)
    (tmp_path / "b.kicad_pcb").write_text(_as_kicad_11(BOARD))
    parts = {p.ref: p for p in kicad.read(tmp_path / "a.kicad_pcb").parts}
    moves = {ref: ((x0 + x1) / 2 + 1.5, (y0 + y1) / 2 - 0.5, k)
             for (ref, k) in (("U1", 1), ("R1", 3)) for x0, y0, x1, y1 in [parts[ref].box()]}
    for name in ("a", "b"):
        importer.place_parts(tmp_path / f"{name}.kicad_pcb", tmp_path / f"{name}_moved.kicad_pcb", moves, strip_routing=False)
    old = {(p.ref, q.number): (q.x, q.y, q.angle) for p in kicad.read(tmp_path / "a_moved.kicad_pcb").parts for q in p.pads}
    new = {(p.ref, q.number): (q.x, q.y, q.angle) for p in kicad.read(tmp_path / "b_moved.kicad_pcb").parts for q in p.pads}
    assert old.keys() == new.keys() and all(math.dist(old[k][:2], new[k][:2]) < 1e-6 and old[k][2] == new[k][2] for k in old)
    text = (tmp_path / "b_moved.kicad_pcb").read_text()
    assert text.count("(transform") == 3 and not re.search(r'\(footprint "[^"]+" \(layer "[^"]+"\) \(at ', text)


@pytest.mark.parametrize("transform", ["(transform (translate 1 2) (rotate 0) (scale -1 1))", "(transform (translate 1 2) (skew 3))"])
def test_a_transform_edaroute_cant_apply_is_refused(tmp_path, transform):
    (tmp_path / "b.kicad_pcb").write_text(re.sub(r'\(at 10 10 90\)', transform, BOARD, count=1))
    with pytest.raises(ValueError, match="can't apply"):
        kicad.read(tmp_path / "b.kicad_pcb")


def test_kicad11_pad_transform_reads_and_rotates(tmp_path):
    board_k11 = re.sub(
        r'\(pad "1" smd rect \(at (-?\S+) (-?\S+?)(?: (-?\S+?))?\)',
        lambda m: f'(pad "1" smd rect (transform (translate {m.group(1)} {m.group(2)}) (rotate {m.group(3) or 0}) (scale 1 1))',
        _as_kicad_11(BOARD),
    )
    (tmp_path / "k11.kicad_pcb").write_text(board_k11)
    (tmp_path / "k10.kicad_pcb").write_text(BOARD)
    p10 = {(p.ref, q.number): (q.x, q.y, q.angle) for p in kicad.read(tmp_path / "k10.kicad_pcb").parts for q in p.pads}
    p11 = {(p.ref, q.number): (q.x, q.y, q.angle) for p in kicad.read(tmp_path / "k11.kicad_pcb").parts for q in p.pads}
    assert all(math.dist(p10[k][:2], p11[k][:2]) < 1e-6 and p10[k][2] == p11[k][2] for k in p10)
    part_u1 = next(p for p in kicad.read(tmp_path / "k11.kicad_pcb").parts if p.ref == "U1")
    cx, cy = (part_u1.box()[0] + part_u1.box()[2]) / 2, (part_u1.box()[1] + part_u1.box()[3]) / 2
    importer.place_parts(tmp_path / "k11.kicad_pcb", tmp_path / "rot.kicad_pcb", {"U1": (cx, cy, 1)}, strip_routing=False)
    rot_u1 = next(p for p in kicad.read(tmp_path / "rot.kicad_pcb").parts if p.ref == "U1")
    pad1 = next(q for q in rot_u1.pads if q.number == "1")
    assert pad1.angle == (p11[("U1", "1")][2] + 90.0) % 360
