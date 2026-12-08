"""refine: its moves and legality, and that a move written to KiCad lands where the critic saw it."""
import json
import math

import pytest

from edaroute import importer, kicad, refine

from .test_export import BOARD


def _edaloop():
    """Where to find edaloop for the tests that run its critic: importable already, or $EDALOOP (its repository)."""
    import os
    try:
        refine.use_edaloop(os.environ.get("EDALOOP"))
    except refine.EdaloopMissing:
        pytest.skip("edaloop not importable (set EDALOOP to its repository)")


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
    _edaloop()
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


# ------------------------------------------------------------------------------------------------ R3: the move log

def test_each_kept_move_is_described(tmp_path):
    _, layout = _layout(tmp_path)
    c0 = layout.centre0
    ux, uy = c0["U1"]
    nudge = refine.describe_move({}, {"U1": (ux + 0.5, uy, 0)}, c0, 1, 20.4, 19.4)
    assert nudge == {"pass": 1, "kind": "nudge", "cost_before": 20.4, "cost_after": 19.4, "parts": [
        {"ref": "U1", "dx": 0.5, "dy": 0.0, "rotation": 0, "x": round(ux + 0.5, 6), "y": round(uy, 6), "quarter_turns": 0}]}
    turn = refine.describe_move({"U1": (ux + 0.5, uy, 0)}, {"U1": (ux + 0.5, uy, 3)}, c0, 2, 19.4, 18.0)
    assert turn["kind"] == "turn" and turn["parts"][0]["rotation"] == 270 and turn["parts"][0]["dx"] == 0
    a, b = (1.0, 2.0, 1), (5.0, 2.0, 0)
    swap = refine.describe_move({"C1": a, "C2": b}, {"C1": (5.0, 2.0, 1), "C2": (1.0, 2.0, 0)}, c0, 3, 18.0, 17.0)
    assert swap["kind"] == "swap" and [(p["ref"], p["dx"], p["rotation"]) for p in swap["parts"]] == [("C1", 4.0, 0), ("C2", -4.0, 0)]
    assert refine.move_text(nudge) == "U1 nudge (+0.5, +0) mm" and refine.move_text(swap) == "swap C1 <-> C2"


def test_replaying_the_kept_moves_reproduces_the_board(tmp_path):
    board, layout = _layout(tmp_path)
    c0 = layout.centre0
    steps = [{"U1": (c0["U1"][0] + 1, c0["U1"][1], 0)},
             {"U1": (c0["U1"][0] + 1, c0["U1"][1], 1)},
             {"U1": (c0["U1"][0] + 1, c0["U1"][1] - 0.25, 1), "R1": (c0["R1"][0], c0["R1"][1] + 2, 2)}]
    kept, state = [], {}
    for i, after in enumerate(steps):
        after = {**state, **after}
        kept.append(refine.describe_move(state, after, c0, 1, 10.0 - i, 9.0 - i))
        state = after
    report = {"kept": kept, "placements": refine.placements(state)}
    report = json.loads(json.dumps(report))                                       # as read back from the .refine.json
    got = refine.replay_state(board, report)
    assert got.keys() == state.keys()
    for r in state:
        assert math.dist(got[r][:2], state[r][:2]) < 1e-6 and got[r][2] == state[r][2]
        assert (report["placements"][r]["x"], report["placements"][r]["quarter_turns"]) == (round(state[r][0], 6), state[r][2])
    importer.place_parts(tmp_path / "b.kicad_pcb", tmp_path / "direct.kicad_pcb", state, strip_routing=False)
    refine.replay(tmp_path / "b.kicad_pcb", report, tmp_path / "replayed.kicad_pcb", log=lambda *_: None)
    assert (tmp_path / "replayed.kicad_pcb").read_text() == (tmp_path / "direct.kicad_pcb").read_text()


def test_replay_on_the_wrong_board_says_so(tmp_path):
    board, layout = _layout(tmp_path)
    c0 = layout.centre0
    move = refine.describe_move({}, {"U1": (c0["U1"][0] + 1, c0["U1"][1], 0)}, c0, 1, 2.0, 1.0)
    move["parts"][0]["x"] += 3                                                       # as if U1 started elsewhere
    with pytest.raises(ValueError, match="board it refined"):
        refine.replay_state(board, {"kept": [move]})


def test_a_real_refine_records_moves_that_replay_to_its_output(tmp_path):
    _edaloop()
    (tmp_path / "b.kicad_pcb").write_text(BOARD)
    (tmp_path / "chains.yaml").write_text("chains:\n  - {net: RF1, entry: J1.2, exit: U1.1}\n")
    r = refine.refine(tmp_path / "b.kicad_pcb", tmp_path / "chains.yaml", tmp_path / "out.kicad_pcb", budget_s=60, workers=2,
                      log=lambda *_: None)
    r = json.loads(json.dumps(r, default=str))
    assert r["kept"], "the tiny board has moves worth keeping"
    assert r["kept"][0]["cost_before"] == r["start_cost"] and r["kept"][-1]["cost_after"] == r["cost"]
    for a, b in zip(r["kept"], r["kept"][1:]):
        assert b["cost_before"] == a["cost_after"] and a["cost_after"] < a["cost_before"]
    for m in r["kept"]:
        assert m["kind"] in ("nudge", "turn", "swap", "group_nudge")
        assert all(set(p) == {"ref", "dx", "dy", "rotation", "x", "y", "quarter_turns"} for p in m["parts"])
    assert sorted(r["placements"]) == r["moved"]
    refine.replay(tmp_path / "b.kicad_pcb", r, tmp_path / "replayed.kicad_pcb", log=lambda *_: None)
    assert (tmp_path / "replayed.kicad_pcb").read_text() == (tmp_path / "out.kicad_pcb").read_text()


# ------------------------------------------------------------------------------------------------ R4: the chain spec beside the board

def test_chains_default_to_the_one_edaloop_build_writes(tmp_path):
    board = tmp_path / "gain_block.kicad_pcb"
    board.write_text(BOARD)
    assert refine.default_chains(board) == tmp_path / "chains_gain_block.yaml"
    with pytest.raises(FileNotFoundError, match="chains_gain_block.yaml"):
        refine.find_chains(board)
    (tmp_path / "chains_gain_block.yaml").write_text("chains: []\n")
    assert refine.find_chains(board) == tmp_path / "chains_gain_block.yaml"
    (tmp_path / "other.yaml").write_text("chains: []\n")
    assert refine.find_chains(board, tmp_path / "other.yaml") == tmp_path / "other.yaml"      # a named one wins
    with pytest.raises(FileNotFoundError, match="nope.yaml"):
        refine.find_chains(board, tmp_path / "nope.yaml")


def test_cli_parses_with_and_without_chains(tmp_path, monkeypatch):
    from edaroute import cli
    seen = {}

    def fake(board, chains, out, *a, **k):
        seen.update(board=board, chains=chains, out=out)
        return {}
    monkeypatch.setattr(refine, "use_edaloop", lambda *_: None)
    monkeypatch.setattr(refine, "refine", fake)
    (tmp_path / "b.kicad_pcb").write_text(BOARD)
    (tmp_path / "chains_b.yaml").write_text("chains: []\n")
    (tmp_path / "c.yaml").write_text("chains: []\n")
    assert cli.main(["refine", str(tmp_path / "b.kicad_pcb"), str(tmp_path / "o.kicad_pcb")]) == 0
    assert seen["chains"] == tmp_path / "chains_b.yaml" and seen["out"] == tmp_path / "o.kicad_pcb"
    assert cli.main(["refine", str(tmp_path / "b.kicad_pcb"), str(tmp_path / "c.yaml"), str(tmp_path / "o.kicad_pcb")]) == 0
    assert seen["chains"] == tmp_path / "c.yaml"
    # forgetting OUT must not write over the chain spec
    assert cli.main(["refine", str(tmp_path / "b.kicad_pcb"), str(tmp_path / "c.yaml")]) == 2
    assert (tmp_path / "c.yaml").read_text() == "chains: []\n"
    (tmp_path / "chains_b.yaml").unlink()
    assert cli.main(["refine", str(tmp_path / "b.kicad_pcb"), str(tmp_path / "o.kicad_pcb")]) == 2
    # --no-chains and --profile allow refining non-RF boards without a chain spec
    assert cli.main(["refine", str(tmp_path / "b.kicad_pcb"), "--no-chains", "-o", str(tmp_path / "o_nc.kicad_pcb")]) == 0
    assert seen["chains"] is None and seen["out"] == tmp_path / "o_nc.kicad_pcb"
    assert cli.main(["refine", str(tmp_path / "b.kicad_pcb"), "--profile", "miniaturize", "-o", str(tmp_path / "o_prof.kicad_pcb")]) == 0
    assert seen["chains"] is None and seen["out"] == tmp_path / "o_prof.kicad_pcb"
    assert refine.find_chains(tmp_path / "b.kicad_pcb", optional=True) is None
    # -o/--output and --chains flags also work alongside positional form.
    assert cli.main(["refine", str(tmp_path / "b.kicad_pcb"), "--chains", str(tmp_path / "c.yaml"), "-o", str(tmp_path / "o2.kicad_pcb")]) == 0
    assert seen["chains"] == tmp_path / "c.yaml" and seen["out"] == tmp_path / "o2.kicad_pcb"


def test_group_candidates_and_chain_groups_and_kicad_cli_from_edaloop(tmp_path, monkeypatch):
    from edaroute import cli
    (tmp_path / "b.kicad_pcb").write_text(BOARD)
    board = kicad.read(tmp_path / "b.kicad_pcb")
    groups = refine._chain_groups([("RF1", ("U1", "1"), ("R1", "1")), ("RF2", ("R1", "2"), ("J1", "1"))], {"U1", "R1"})
    assert groups == [["R1", "U1"]]
    layout = refine.Layout(board, {"J1"})
    cands = layout.group_candidates(groups[0], {})
    assert len(cands) == len(refine.GROUP_NUDGES)
    move = refine.describe_move({}, cands[0], layout.centre0, 1, 10.0, 8.0)
    assert move["kind"] == "group_nudge" and "group [R1, U1]" in refine.move_text(move)
    replayed = refine.replay_state(board, {"kept": [move]})
    assert replayed.keys() == {"R1", "U1"}
    _ = cli  # keep unused check clean


def test_kicad_cli_resolves_through_edaloop_toolchain(monkeypatch, tmp_path):
    import sys
    import types

    fake_cli = tmp_path / "k11-cli"
    fake_cli.write_text("")
    monkeypatch.delenv("KICAD_CLI", raising=False)
    fake_tc = types.SimpleNamespace(paths=lambda: {"kicad_cli": str(fake_cli)})
    fake_pkg = types.SimpleNamespace(toolchain=fake_tc)
    monkeypatch.setitem(sys.modules, "edaloop", fake_pkg)
    monkeypatch.setitem(sys.modules, "edaloop.toolchain", fake_tc)
    assert refine.kicad_cli() == str(fake_cli)
