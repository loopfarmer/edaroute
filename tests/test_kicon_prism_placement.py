"""Tests for KiCon Europe & KiCAD-Prism inspired placement features in edaroute."""
from __future__ import annotations

from pathlib import Path

from edaroute import dru, guidelines, importer, ipc_bridge, kicad, refine


def _demo_board(tmp_path: Path) -> Path:
    p = tmp_path / "demo.kicad_pcb"
    p.write_text(
        """(kicad_pcb (version 20241229) (generator "edaroute-test")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (net 0 "")
  (net 1 "RF_IN")
  (net 2 "CLK_HSI")
  (net 3 "GND")
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts") (stroke (width 0.1) (type solid)))
  (footprint "Resistor_SMD:R_0603"
    (layer "F.Cu")
    (at 10 10 0)
    (property "Reference" "R1" (at 0 -2 0))
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.8) (layers "F.Cu") (net 1 "RF_IN"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.8) (layers "F.Cu") (net 3 "GND"))
    (fp_line (start -1.5 -1) (end 1.5 -1) (layer "F.CrtYd"))
    (fp_line (start 1.5 1) (end -1.5 1) (layer "F.CrtYd"))
  )
  (footprint "Capacitor_SMD:C_0402"
    (layer "F.Cu")
    (at 20 10 0)
    (property "Reference" "C1" (at 0 -2 0))
    (pad "1" smd rect (at -0.5 0) (size 0.6 0.6) (layers "F.Cu") (net 2 "CLK_HSI"))
    (pad "2" smd rect (at 0.5 0) (size 0.6 0.6) (layers "F.Cu") (net 3 "GND"))
    (fp_line (start -1.0 -0.8) (end 1.0 -0.8) (layer "F.CrtYd"))
    (fp_line (start 1.0 0.8) (end -1.0 0.8) (layer "F.CrtYd"))
  )
)"""
    )
    return p


def test_dru_parser_and_miniaturize_profile(tmp_path: Path):
    dru_file = tmp_path / "rules.kicad_dru"
    dru_file.write_text(
        '(version 1)\n'
        '(rule "RF_vs_HSI"\n'
        '  (constraint clearance (min 3.5mm))\n'
        '  (condition "A.NetClass == \'RF\' && B.NetClass == \'HSI\'"))\n'
    )
    gl = guidelines.load_guidelines(
        guidelines_path={
            "height_keepouts": [{"name": "low_lid", "rect": [15, 5, 25, 15], "max_height_mm": 1.0, "side": "top"}],
            "bend_zones": [{"name": "hinge", "rect": [26, 0, 32, 30]}],
            "part_heights_mm": {"C1": 2.4},
        },
        profile="miniaturize",
        dru_path=dru_file,
    )
    assert gl.profile == "miniaturize"
    assert any(s.allow_side_flip for s in gl.stages)
    assert gl.dru_clearances and gl.dru_clearances[0]["clearance_mm"] == 3.5

    rs = dru.parse_dru(dru_file)
    assert len(rs.class_clearances) == 1

    pcb_path = _demo_board(tmp_path)
    board = kicad.read(pcb_path)
    layout = refine.Layout(board, fixed=set(), guidelines=gl)
    before = {r: layout.overlaps(r, {}) for r in layout.parts}

    # C1 is on top with height 2.4 mm inside low_lid (max 1.0 mm) -> illegal on top, legal when flipped to bottom!
    assert not layout.legal(["C1"], {"C1": (20.0, 10.0, 0)}, before)
    assert layout.legal(["C1"], {"C1": (20.0, 10.0, 0, True)}, before)

    # Moving C1 into bend_zones [26..32, 0..30] is illegal even on bottom
    assert not layout.legal(["C1"], {"C1": (29.0, 10.0, 0, True)}, before)

    # Moving C1 too close to RF R1 violates DRU RF<->HSI clearance (3.5 mm)
    assert not layout.legal(["C1"], {"C1": (12.0, 10.0, 0)}, before)

    # Verify side flip candidate generation & side-flip export cleanly writes B.Cu
    cands = layout.candidates("C1", {}, allow_side_flip=True)
    assert any(len(c["C1"]) == 4 and c["C1"][3] is True for c in cands)
    flipped_pcb = tmp_path / "flipped.kicad_pcb"
    res = importer.place_parts(pcb_path, flipped_pcb, {"C1": (20.0, 10.0, 0, True)})
    assert res["moved"] == 1
    assert kicad.read(flipped_pcb).parts[1].side == "bottom"


def test_ipc_bridge_discovery_deltas_and_mock_commit(tmp_path: Path):
    sdir = tmp_path / "kicad_socks"
    sdir.mkdir()
    (sdir / "api.sock").write_text("")
    (sdir / "api-2.sock").write_text("")
    socks = ipc_bridge.discover_ipc_sockets(env={"KICAD_API_SOCKET": "ipc:///custom.sock"}, search_dirs=[sdir])
    assert socks[0] == "ipc:///custom.sock"
    assert len(socks) == 3

    before = [{"ref": "R1", "x": 10.0, "y": 10.0, "rotation": 0.0, "side": "top"}]
    after = [{"ref": "R1", "x": 11.5, "y": 10.0, "rotation": 90.0, "side": "top"}]
    deltas = ipc_bridge.compute_placement_deltas(before, after)
    assert len(deltas) == 1 and deltas[0].dx_mm == 1.5 and deltas[0].drot_deg == 90.0

    class _MockBoard:
        def __init__(self):
            self.committed = []

        def get_selected_refs(self):
            return ["R1"]

        def snapshot_parts(self):
            return before

        def apply_deltas(self, rows):
            self.committed.extend(rows)
            return {"count": len(rows)}

    class _MockClient:
        def __init__(self):
            self.b = _MockBoard()

        def get_board(self):
            return self.b

    bridge = ipc_bridge.KiCadIPCBridge(client=_MockClient())
    assert bridge.get_selected_refs() == ["R1"]
    dry = bridge.apply_deltas(deltas, dry_run=True)
    assert dry["dry_run"] is True and dry["warnings"]  # safe_rotation warns about KiCad #26164
    live = bridge.apply_deltas(deltas, dry_run=False)
    assert live["applied"] == 1
    assert len(bridge._connect().get_board().committed) == 1


def test_ipc_bridge_kipy_nm_scaling_and_update():
    class _FakeProtoObj:
        def __init__(self):
            self.proto = object()

    class _FakeText:
        def __init__(self, value: str):
            self.value = value

    class _FakeRefField:
        def __init__(self, value: str):
            self.text = _FakeText(value)

    class _FakeVec(_FakeProtoObj):
        def __init__(self, x_nm: int, y_nm: int):
            super().__init__()
            self.x = x_nm
            self.y = y_nm

    class _FakeAngle:
        def __init__(self, deg: float):
            self.degrees = deg

    class _FakeKipyFp(_FakeProtoObj):
        def __init__(self, ref: str, x_mm: float, y_mm: float, deg: float, layer: int):
            super().__init__()
            self.reference_field = _FakeRefField(ref)
            self.position = _FakeVec(round(x_mm * 1_000_000), round(y_mm * 1_000_000))
            self.orientation = _FakeAngle(deg)
            self.layer = layer

    class _FakeKipyBoard:
        def __init__(self):
            self.fps = [_FakeKipyFp("U1", 12.5, 8.25, 90.0, 0), _FakeKipyFp("C1", 20.0, 10.0, 0.0, 34)]
            self.updated = []

        def get_footprints(self):
            return self.fps

        def get_selection(self):
            return [self.fps[1]]

        def begin_commit(self):
            return "c-1"

        def update_items(self, items):
            self.updated.extend(items)

        def push_commit(self, c, label):
            assert c == "c-1" and "edaroute ipc refine" in label

    class _FakeClient:
        def __init__(self):
            self.b = _FakeKipyBoard()

        def get_board(self):
            return self.b

    bridge = ipc_bridge.KiCadIPCBridge(client=_FakeClient())
    assert bridge.get_selected_refs() == ["C1"]
    snap = bridge.snapshot_parts()
    assert snap[0] == {"ref": "U1", "x": 12.5, "y": 8.25, "rotation": 90.0, "side": "top"}
    assert snap[1]["ref"] == "C1" and snap[1]["x"] == 20.0 and snap[1]["y"] == 10.0
