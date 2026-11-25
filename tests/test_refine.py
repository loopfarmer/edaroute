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


# ------------------------------------------------------------------------------------------------ R1: zone fills

# A board KiCad loads, with a GND pour filled solid across R1's pads, as a fill from before a move would be.
STALE_FILL = """(kicad_pcb (version 20240108) (generator "pcbnew")
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (net 0 "") (net 1 "GND") (net 2 "SIG")
  (gr_rect (start 0 0) (end 20 10) (layer "Edge.Cuts") (stroke (width 0.1) (type solid)))
  (footprint "Pkg:R0402" (layer "F.Cu") (at 10 5)
    (property "Reference" "R1" (at 0 0) (layer "F.SilkS"))
    (pad "1" smd rect (at -0.5 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "GND"))
    (pad "2" smd rect (at 0.5 0) (size 0.5 0.5) (layers "F.Cu") (net 2 "SIG")))
  (zone (net 1) (net_name "GND") (layer "F.Cu") (hatch edge 0.5) (connect_pads (clearance 0.2)) (min_thickness 0.2)
    (fill yes (thermal_gap 0.3) (thermal_bridge_width 0.3))
    (polygon (pts (xy 0 0) (xy 20 0) (xy 20 10) (xy 0 10)))
    (filled_polygon (layer "F.Cu") (pts (xy 1 1) (xy 19 1) (xy 19 9) (xy 1 9))))
)
"""


def _drc_types(path):
    import json
    import subprocess
    out = path.with_suffix(".drc.json")
    subprocess.run([refine.kicad_cli(), "pcb", "drc", "--format", "json", "-o", str(out), str(path)], capture_output=True, check=True)
    return {v["type"] for v in json.loads(out.read_text())["violations"]}


def test_strip_removes_fills_and_keeps_zones(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(STALE_FILL)
    r = refine.settle_zones(tmp_path / "b.kicad_pcb", "strip", log=lambda *_: None)
    assert r == {"zones": 1, "fills": "stripped", "why": "--zones strip"}
    assert refine._zone_counts(tmp_path / "b.kicad_pcb") == (1, 0)
    assert "(polygon" in (tmp_path / "b.kicad_pcb").read_text()


def test_refill_falls_back_to_strip_and_says_why(tmp_path, monkeypatch):
    (tmp_path / "b.kicad_pcb").write_text(STALE_FILL)
    monkeypatch.setenv("KICAD_CLI", str(tmp_path / "no-such-kicad-cli"))
    r = refine.settle_zones(tmp_path / "b.kicad_pcb", "refill", log=lambda *_: None)
    assert r["fills"] == "stripped" and "kicad-cli" in r["why"]
    assert refine._zone_counts(tmp_path / "b.kicad_pcb") == (1, 0)


def test_keep_and_no_zones_and_strip_routing(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(STALE_FILL)
    assert refine.settle_zones(tmp_path / "b.kicad_pcb", "keep", log=lambda *_: None)["fills"] == "stale"
    assert refine._zone_counts(tmp_path / "b.kicad_pcb") == (1, 1)
    assert refine.settle_zones(tmp_path / "b.kicad_pcb", "refill", strip_routing=True)["fills"] == "stripped"
    (tmp_path / "n.kicad_pcb").write_text(BOARD)
    assert refine.settle_zones(tmp_path / "n.kicad_pcb") == {"zones": 0, "fills": "none"}
    with pytest.raises(ValueError):
        refine.settle_zones(tmp_path / "b.kicad_pcb", "refil")


def test_refill_clears_the_stale_fills_clearance_errors(tmp_path):
    if not refine.kicad_cli():
        pytest.skip("no kicad-cli")
    (tmp_path / "b.kicad_pcb").write_text(STALE_FILL)
    assert "clearance" in _drc_types(tmp_path / "b.kicad_pcb")
    r = refine.settle_zones(tmp_path / "b.kicad_pcb", "refill", log=lambda *_: None)
    assert r["fills"] == "refilled" and r["filled_polygons"] >= 1
    assert "clearance" not in _drc_types(tmp_path / "b.kicad_pcb")


# ------------------------------------------------------------------------------------------------ R2: finding edaloop

def _run(args, tmp_path):
    """Run Python in a fresh process without PYTHONPATH, so edaloop is found only where the code under test puts it."""
    import os
    import subprocess
    import sys
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run([sys.executable, *args], check=False, capture_output=True, text=True, env=env, cwd=tmp_path)


def _fake_edaloop(root):
    for f in ("src/edaloop/__init__.py", "src/edaloop/placement.py", "src/edaloop/scripts/__init__.py", "src/edaloop/scripts/kicad_pcb.py"):
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text("")
    return root


def test_without_edaloop_refine_says_how_to_fix_it(tmp_path):
    if _run(["-c", "import edaloop"], tmp_path).returncode == 0:
        pytest.skip("edaloop is installed in this environment")
    (tmp_path / "b.kicad_pcb").write_text(BOARD)
    (tmp_path / "chains.yaml").write_text("chains:\n  - {net: RF1, entry: J1.2, exit: U1.1}\n")
    r = _run(["-m", "edaroute.cli", "refine", "b.kicad_pcb", "chains.yaml", "out.kicad_pcb"], tmp_path)
    assert r.returncode == 2 and "Traceback" not in r.stderr
    assert "--edaloop" in r.stderr and "isn't importable" in r.stderr
    assert not (tmp_path / "out.kicad_pcb").exists()


def test_edaloop_path_that_isnt_one(tmp_path):
    with pytest.raises(refine.EdaloopMissing, match="no edaloop package there"):
        refine.use_edaloop(tmp_path)


def test_edaloop_path_puts_its_src_on_the_import_path(tmp_path):
    repo = _fake_edaloop(tmp_path / "edaloop-repo")
    code = (f"from edaroute import refine; p = refine.use_edaloop({str(repo)!r}); "
            f"assert str(p) == {str((repo / 'src' / 'edaloop').resolve())!r}, p; print('ok')")
    r = _run(["-c", code], tmp_path)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr
    r = _run(["-c", code.replace(repr(str(repo)), repr(str(repo / "src")), 1)], tmp_path)     # the src dir works too
    assert r.returncode == 0, r.stderr


def test_edaloop_missing_a_dependency_is_named(tmp_path):
    repo = _fake_edaloop(tmp_path / "edaloop-repo")
    (repo / "src/edaloop/placement.py").write_text("import no_such_dependency_xyz\n")
    r = _run(["-c", f"from edaroute import refine; refine.use_edaloop({str(repo)!r})"], tmp_path)
    assert "no_such_dependency_xyz" in r.stderr and "EdaloopMissing" in r.stderr
