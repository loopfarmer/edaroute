"""refine: its moves and legality, and that a move written to KiCad lands where the critic saw it."""
import math

import pytest

from edaroute import importer, kicad, refine

from .test_export import BOARD


def _layout(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(BOARD)
    board = kicad.read(tmp_path / "b.kicad_pcb")
    return board, refine.Layout(board, {"J1"})


def test_candidates_nudge_turn_and_swap(tmp_path):
    _, layout = _layout(tmp_path)
    cands = layout.candidates("U1", {})
    assert len(cands) == 16 + 3                                   # no other QFN to swap with
    cx, cy = layout.centre0["U1"]
    assert {(round(c["U1"][0] - cx, 2), round(c["U1"][1] - cy, 2)) for c in cands[:16]} == {
        (s * d, 0) for d in (0.25, 0.5, 1, 2) for s in (1, -1)} | {(0, s * d) for d in (0.25, 0.5, 1, 2) for s in (1, -1)}
    assert [c["U1"][2] for c in cands[16:]] == [1, 2, 3]


def test_legality(tmp_path):
    _, layout = _layout(tmp_path)
    before = {r: layout.overlaps(r, {}) for r in layout.parts}
    cx, cy = layout.centre0["U1"]
    assert layout.legal(["U1"], {"U1": (cx + 1, cy, 0)}, before)
    assert not layout.legal(["U1"], {"U1": (cx - 9, cy, 0)}, before)                 # past the outline's left edge
    jx, jy = layout.centre0["J1"]
    assert not layout.legal(["U1"], {"U1": (jx, jy, 0)}, before)                     # on top of J1's pads


def test_a_written_move_lands_where_the_critic_saw_it(tmp_path):
    pytest.importorskip("edaloop")
    (tmp_path / "b.kicad_pcb").write_text(BOARD)
    (tmp_path / "chains.yaml").write_text("chains:\n  - {net: RF1, entry: J1.2, exit: U1.1}\n")
    refine._init(str(tmp_path / "b.kicad_pcb"), str(tmp_path / "chains.yaml"))
    cx, cy = refine._W["centre"]["U1"]
    moves = {"U1": (cx + 3.0, cy - 2.0, 1), "R1": (*refine._W["centre"]["R1"], 3)}
    refine._apply(moves)
    seen = {(p.ref, p.num): (p.x, p.y) for p in refine._W["board"].pads}
    importer.place_parts(tmp_path / "b.kicad_pcb", tmp_path / "moved.kicad_pcb", moves, strip_routing=False)
    for part in kicad.read(tmp_path / "moved.kicad_pcb").parts:
        for pad in part.pads:
            assert math.dist((pad.x, pad.y), seen[(part.ref, pad.number)]) < 1e-6
