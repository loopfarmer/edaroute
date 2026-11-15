"""Tests that need no third-party checkout: a hand-written Bookshelf design."""
from pathlib import Path

from edaroute import bench, bookshelf


def _write(tmp: Path, pl: str) -> Path:
    (tmp / "t.aux").write_text("RowBasedPlacement : t.nodes t.nets t.pl t.scl\n")
    (tmp / "t.nodes").write_text("UCLA nodes 1.0\nNumNodes : 4\nNumTerminals : 0\nA 10 10\nB 10 10\nC 10 10\nD 10 10\n")
    (tmp / "t.nets").write_text("UCLA nets 1.0\nNumNets : 2\nNumPins : 4\n"
                                "NetDegree : 2 N1\n\tA I : 0 0\n\tB I : 0 0\n"
                                "NetDegree : 2 N2\n\tC I : 0 0\n\tD I : 0 0\n")
    (tmp / "t.pl").write_text("UCLA pl 1.0\n" + pl)
    (tmp / "t.scl").write_text("UCLA scl 1.0\nNumRows : 3\n")
    return tmp / "t.aux"


def test_bookshelf_reads_nodes_nets_and_placement(tmp_path):
    d = bookshelf.read(_write(tmp_path, "A 0 0 : N\nB 100 0 : N\nC 0 100 : N\nD 100 100 : N /FIXED\n"))
    assert len(d.nodes) == 4 and [len(n.pins) for n in d.nets] == [2, 2] and d.rows == 3
    assert d.pin_xy(d.nets[0].pins[1]) == (105.0, 5.0) and d.nodes["D"].fixed


def test_pin_offset_turns_with_orientation(tmp_path):
    d = bookshelf.read(_write(tmp_path, "A 0 0 : E\nB 0 0 : N\nC 0 0 : N\nD 0 0 : N\n"))
    d.nets[0].pins[0].dx = 3
    assert d.pin_xy(d.nets[0].pins[0]) == (5.0, 2.0)       # +x turned east lands at -y


def test_two_parallel_nets_never_cross_and_two_crossed_nets_do(tmp_path):
    parallel = bench.score(bookshelf.read(_write(tmp_path, "A 0 0 : N\nB 100 0 : N\nC 0 100 : N\nD 100 100 : N\n")))
    crossed = bench.score(bookshelf.read(_write(tmp_path, "A 0 0 : N\nB 100 100 : N\nC 0 100 : N\nD 100 0 : N\n")))
    assert parallel["crossings"] == 0 and crossed["crossings"] == 1
    assert parallel["hpwl_mm"] == 20.0                        # 2 x 100 units at the assumed 0.1 mm


def test_a_placer_output_can_be_scored_against_the_design(tmp_path):
    aux = _write(tmp_path, "A 0 0 : N\nB 100 100 : N\nC 0 100 : N\nD 100 0 : N\n")
    (tmp_path / "out.pl").write_text("UCLA pl 1.0\nA 0 0 : N\nB 100 0 : N\nC 0 100 : N\nD 100 100 : N\n")
    assert bench.score(bookshelf.read(aux))["crossings"] == 1
    assert bench.score(bookshelf.read(aux, tmp_path / "out.pl"))["crossings"] == 0
