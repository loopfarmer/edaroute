"""Tests for multi-stage, mixed-weighting placement guidelines, physical guardrails, and KiCad 11 auto-detection."""
from __future__ import annotations

from pathlib import Path

import pytest

from edaroute import cli, guidelines, kicad, refine

BOARD = """(kicad_pcb (version 20240108) (generator "t")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
  (net 0 "") (net 1 "RF1") (net 2 "PWR") (net 3 "GND")
  (footprint "L:J" (at 5 10) (property "Reference" "J1")
    (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))
    (pad "1" smd rect (at 0 0) (size 0.8 0.8) (layers "F.Cu") (net 1 "RF1")))
  (footprint "L:R" (at 15 10) (property "Reference" "U1")
    (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))
    (pad "1" smd rect (at 0 0) (size 0.8 0.8) (layers "F.Cu") (net 1 "RF1"))
    (pad "2" smd rect (at 0 1) (size 0.6 0.6) (layers "F.Cu") (net 2 "PWR")))
  (footprint "L:REG" (at 28 10) (property "Reference" "U2")
    (fp_rect (start -1.5 -1.5) (end 1.5 1.5) (layer "F.CrtYd"))
    (pad "1" smd rect (at 0 0) (size 0.8 0.8) (layers "F.Cu") (net 2 "PWR")))
  (footprint "L:ISO" (at 22 20) (property "Reference" "T1")
    (fp_rect (start -2 -2) (end 2 2) (layer "F.CrtYd"))
    (pad "1" smd rect (at -1 0) (size 0.8 0.8) (layers "F.Cu") (net 3 "GND")))
  (gr_rect (start 0 0) (end 45 30) (layer "Edge.Cuts"))
)
"""


def test_guidelines_load_and_rotation_lock_and_moat_enforcement(tmp_path):
    bp = tmp_path / "b.kicad_pcb"
    bp.write_text(BOARD)
    gl_path = tmp_path / "guide.yaml"
    gl_path.write_text(
        "profile: rf_hsi_power_default\n"
        "locked_rotation:\n"
        "  - '^U1$'\n"
        "moat_barriers:\n"
        "  - {name: eth_moat, rect: [21, 18, 23, 22], allowed_refs: ['^T1$']}\n"
        "rigid_clusters:\n"
        "  - [U1, U2]\n"
        "power_rails:\n"
        "  - {net: PWR, source: U2.1, loads: {U1.2: 2.0}}\n"
    )
    gl = guidelines.load_guidelines(guidelines_path=gl_path)
    assert gl.profile == "rf_hsi_power_default"
    assert [s.name for s in gl.stages] == ["rf_hsi_anchor", "power_thermal", "escape_polish"]
    assert gl.rotation_locked("U1")
    assert gl.rotation_locked("T1")   # moat barrier parts have rotation automatically locked

    layout = refine.Layout(kicad.read(bp), {"J1"}, guidelines=gl)
    before = {r: layout.overlaps(r, {}) for r in layout.parts}
    u1_cands = layout.candidates("U1", {})
    assert all(c["U1"][2] == 0 for c in u1_cands), "locked_rotation must block U1 turns"

    # Moving non-barrier U2 into eth_moat must be illegal
    bad_moat = {"U2": (22.0, 20.0, 0)}
    assert not layout.legal(["U2"], bad_moat, before)
    # Rotating barrier part T1 must be illegal
    assert not layout.legal(["T1"], {"T1": (22.0, 20.0, 1)}, before)


def test_multistage_refine_with_mixed_weights_and_replay(tmp_path):
    pytest.importorskip("edaloop")
    bp = tmp_path / "b.kicad_pcb"
    bp.write_text(BOARD)
    ch = tmp_path / "chains_b.yaml"
    ch.write_text(
        "chains:\n"
        "  - {net: RF1, entry: J1.1, exit: U1.1}\n"
        "power_rails:\n"
        "  - {net: PWR, source: U2.1, loads: {U1.2: 2.0}}\n"
    )
    out = tmp_path / "refined.kicad_pcb"
    r = refine.refine(
        bp, ch, out, fixed="^J", budget_s=15.0, passes=2, workers=1, zones="strip",
        profile="rf_hsi_power_default", log=lambda *_: None,
    )
    assert r["profile"] == "rf_hsi_power_default"
    assert [s["name"] for s in r["stages"]] == ["rf_hsi_anchor", "power_thermal", "escape_polish"]
    assert out.is_file()
    # Replay must reproduce refined output byte-for-byte
    rep = tmp_path / "replayed.kicad_pcb"
    refine.replay(bp, r, rep, zones="strip", log=lambda *_: None)
    assert rep.read_text() == out.read_text()


def test_kicad11_board_header_triggers_nightly_probe(tmp_path, monkeypatch):
    k11 = tmp_path / "k11.kicad_pcb"
    k11.write_text('(kicad_pcb (version 20261031) (footprint "L:R" (transform (at 0 0 0))))')
    monkeypatch.delenv("KICAD_CLI", raising=False)
    fake_nightly = Path.home() / "Applications" / "KiCad-nightly" / "KiCad.app" / "Contents" / "MacOS" / "kicad-cli"
    if fake_nightly.exists():
        assert refine.kicad_cli(k11) == str(fake_nightly)
    assert refine._is_kicad11_board(k11)


def test_cli_accepts_profile_guidelines_and_lock_rotation(tmp_path, monkeypatch):
    seen = {}

    def fake(*a, **k):
        seen.update(k)
        return {}

    monkeypatch.setattr(refine, "use_edaloop", lambda *_: None)
    monkeypatch.setattr(refine, "refine", fake)
    (tmp_path / "b.kicad_pcb").write_text(BOARD)
    (tmp_path / "chains_b.yaml").write_text("chains:\n  - {net: RF1, entry: J1.1, exit: U1.1}\n")
    (tmp_path / "g.yaml").write_text("profile: mixed_hdi\n")
    rc = cli.main([
        "refine", str(tmp_path / "b.kicad_pcb"), str(tmp_path / "o.kicad_pcb"),
        "--profile", "mixed_hdi", "--guidelines", str(tmp_path / "g.yaml"), "--lock-rotation", "^T",
    ])
    assert rc == 0
    assert seen["profile"] == "mixed_hdi"
    assert seen["guidelines"] == tmp_path / "g.yaml"
    assert seen["lock_rotation"] == "^T"


def test_analytical_global_place_legalize_and_refine_seed(tmp_path):
    from edaroute import analytical

    bp = tmp_path / "an.kicad_pcb"
    bp.write_text(BOARD)
    board = kicad.read(bp)
    gl = guidelines.load_guidelines(
        guidelines_path={
            "profile": "analytical_mixed",
            "moat_barriers": [{"name": "m1", "rect": [20.0, 18.0, 24.0, 22.0], "allowed_refs": ["^T"]}],
        }
    )
    fixed = {"J1"}
    targets = analytical.quadratic_global_place(board, fixed, guidelines=gl, rf_nets={"RF1"})
    assert "U1" in targets and "U2" in targets
    state = analytical.legalize_placement(board, targets, fixed, guidelines=gl, rf_nets={"RF1"})
    layout = refine.Layout(board, fixed, guidelines=gl)
    before = {r: layout.overlaps(r, {}) for r in layout.parts}
    assert layout.legal(list(state), state, before)

    pytest.importorskip("edaloop")
    ch = tmp_path / "chains_an.yaml"
    ch.write_text("chains:\n  - {net: RF1, entry: J1.1, exit: U1.1}\n")
    out = tmp_path / "an_refined.kicad_pcb"
    r = refine.refine(
        bp, ch, out, fixed="^J", budget_s=12.0, passes=2, workers=1, zones="strip",
        profile="analytical_mixed", analytical_seed=True, log=lambda *_: None,
    )
    assert r["analytical_seed"]["ran"] is True
    assert out.is_file()


def test_dru_edge_clearance_and_body_clearance_enforcement(tmp_path):
    bp = tmp_path / "edge.kicad_pcb"
    bp.write_text(BOARD)
    dru_p = tmp_path / "edge.kicad_dru"
    dru_p.write_text('(version 1)\n(rule "Edge" (constraint edge_clearance (min 0.5mm)) (severity error))\n')
    gl = guidelines.load_guidelines(guidelines_path={"body_clearance_mm": 0.5}, dru_path=dru_p)
    assert gl.edge_clearance_mm == pytest.approx(0.5)
    assert gl.body_clearance_mm == pytest.approx(0.5)

    layout = refine.Layout(kicad.read(bp), {"J1"}, guidelines=gl)
    before = {r: layout.overlaps(r, {}) for r in layout.parts}
    # U1 has 2x2mm courtyard (radius 1.0): moving center to x=1.2 leaves 0.2mm to x=0 edge (< 0.5mm edge_clearance_mm) -> illegal!
    assert not layout.legal(["U1"], {"U1": (1.2, 10.0, 0)}, before)
    assert layout.legal(["U1"], {"U1": (1.6, 10.0, 0)}, before)
    # Moving U1 center to x=25.3 beside U2 at x=28.0 (radius 1.5 -> gap = 28.0 - 1.5 - (25.3 + 1.0) = 0.2mm < 0.5mm body_clearance_mm) -> illegal!
    assert not layout.legal(["U1"], {"U1": (25.3, 10.0, 0)}, before)




def test_moats_come_from_edaloop_isolation_section(tmp_path):
    iso = {"barriers": [{"name": "ETH", "side_a": ["PRI_*"], "gap_mm": 2.0, "allowed_refs": ["^T1$"], "rect": [44.5, 52, 0, 0]},
                        {"name": "NORECT", "side_a": ["X"], "gap_mm": 1.0}]}
    (tmp_path / "edaloop.yaml").write_text(__import__("yaml").safe_dump({"isolation": iso}))
    g = guidelines.load_guidelines(None, edaloop_path=tmp_path / "edaloop.yaml")
    (m,) = g.moat_barriers
    assert m.name == "ETH" and m.rect == (0.0, 0.0, 44.5, 52.0) and m.is_allowed("T1") and not m.is_allowed("T10")
    g2 = guidelines.load_guidelines({"isolation": iso})
    assert [x.name for x in g2.moat_barriers] == ["ETH"]


def test_find_edaloop_yaml_walks_up_from_the_board(tmp_path):
    (tmp_path / "edaloop.yaml").write_text("name: t\n")
    deep = tmp_path / "layout" / "b"
    deep.mkdir(parents=True)
    assert guidelines.find_edaloop_yaml(deep / "b.kicad_pcb") == tmp_path / "edaloop.yaml"
    assert guidelines.find_edaloop_yaml(deep / "b.kicad_pcb", levels=1) is None
