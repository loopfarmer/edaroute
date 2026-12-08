"""Tests for edaroute Roadmap Steps 2-5: critic-aware analytical, PT, partitioning, PathFinder, regional."""
from __future__ import annotations

import json
import math
from pathlib import Path

from edaroute import analytical, bench, bookshelf, cli, coarse_route, kicad, partition, refine, regional


def _roadmap_board(tmp_path: Path) -> Path:
    p = tmp_path / "roadmap.kicad_pcb"
    p.write_text(
        """(kicad_pcb (version 20241229) (generator "edaroute-test")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (net 0 "")
  (net 1 "RF_1")
  (net 2 "RF_2")
  (net 3 "SIG_A")
  (net 4 "SIG_B")
  (net 5 "+3V3")
  (net 6 "GND")
  (gr_rect (start 0 0) (end 80 40) (layer "Edge.Cuts") (stroke (width 0.1) (type solid)))
  (footprint "Conn:SMA" (layer "F.Cu") (at 8 20 0)
    (property "Reference" "J1" (at 0 -2 0))
    (pad "1" smd rect (at 0 0) (size 0.8 0.8) (layers "F.Cu") (net 1 "RF_1"))
    (pad "2" smd rect (at -1 0) (size 0.8 0.8) (layers "F.Cu") (net 6 "GND"))
  )
  (footprint "IC:LNA" (layer "F.Cu") (at 24 20 0)
    (property "Reference" "U1" (at 0 -2 0))
    (pad "1" smd rect (at -1 0) (size 0.6 0.6) (layers "F.Cu") (net 1 "RF_1"))
    (pad "2" smd rect (at 1 0) (size 0.6 0.6) (layers "F.Cu") (net 2 "RF_2"))
    (pad "3" smd rect (at 0 -1) (size 0.6 0.6) (layers "F.Cu") (net 5 "+3V3"))
    (pad "4" smd rect (at 0 1) (size 0.6 0.6) (layers "F.Cu") (net 6 "GND"))
  )
  (footprint "Cap:C0402" (layer "F.Cu") (at 24 26 0)
    (property "Reference" "C1" (at 0 -2 0))
    (pad "1" smd rect (at -0.5 0) (size 0.5 0.5) (layers "F.Cu") (net 5 "+3V3"))
    (pad "2" smd rect (at 0.5 0) (size 0.5 0.5) (layers "F.Cu") (net 6 "GND"))
  )
  (footprint "Res:R0402" (layer "F.Cu") (at 16 20 0)
    (property "Reference" "R1" (at 0 -2 0))
    (pad "1" smd rect (at -0.5 0) (size 0.5 0.5) (layers "F.Cu") (net 3 "SIG_A"))
    (pad "2" smd rect (at 0.5 0) (size 0.5 0.5) (layers "F.Cu") (net 4 "SIG_B"))
  )
  (footprint "Conn:SMA2" (layer "F.Cu") (at 70 20 0)
    (property "Reference" "J2" (at 0 -2 0))
    (pad "1" smd rect (at 0 0) (size 0.8 0.8) (layers "F.Cu") (net 2 "RF_2"))
    (pad "2" smd rect (at 1 0) (size 0.8 0.8) (layers "F.Cu") (net 6 "GND"))
  )
  (footprint "IC:MCU" (layer "F.Cu") (at 60 30 0)
    (property "Reference" "U2" (at 0 -2 0))
    (pad "1" smd rect (at -1 0) (size 0.6 0.6) (layers "F.Cu") (net 3 "SIG_A"))
    (pad "2" smd rect (at 1 0) (size 0.6 0.6) (layers "F.Cu") (net 4 "SIG_B"))
    (pad "3" smd rect (at 0 -1) (size 0.6 0.6) (layers "F.Cu") (net 5 "+3V3"))
    (pad "4" smd rect (at 0 1) (size 0.6 0.6) (layers "F.Cu") (net 6 "GND"))
    (pad "5" smd rect (at -1 1) (size 0.6 0.6) (layers "F.Cu") (net 6 "GND"))
    (pad "6" smd rect (at 1 1) (size 0.6 0.6) (layers "F.Cu") (net 6 "GND"))
    (pad "7" smd rect (at -1 -1) (size 0.6 0.6) (layers "F.Cu") (net 6 "GND"))
    (pad "8" smd rect (at 1 -1) (size 0.6 0.6) (layers "F.Cu") (net 6 "GND"))
  )
)"""
    )
    return p


def test_step2_critic_aware_analytical_and_parallel_tempering(tmp_path: Path):
    pcb = _roadmap_board(tmp_path)
    board = kicad.read(pcb)
    chains = [("RF_1", ("J1", "1"), ("U1", "1")), ("RF_2", ("U1", "2"), ("J2", "1"))]

    # R1 starts right on the RF corridor (16, 20) between J1 (8, 20) and U1 (24, 20) -> corridor force must push it off y=20!
    placed = analytical.quadratic_global_place(
        board,
        fixed_refs={"J1", "J2"},
        rf_nets={"RF_1", "RF_2"},
        chains=chains,
        critic_weights={"rf_align": 1.5, "rf_corridor": 4.0, "escape_halo": 1.0, "rudy_overflow": 1.2},
        iterations=35,
    )
    assert abs(placed["R1"][1] - 20.0) > 0.25

    pt_out = tmp_path / "pt_out.kicad_pcb"
    pt_res = refine.parallel_tempering_refine(
        pcb,
        out_path=pt_out,
        replicas=4,
        steps=24,
        swap_every=4,
        seed=7,
        fixed=r"^J",
        zones="strip",
    )
    assert pt_out.exists()
    assert pt_res["replicas"] == 4
    assert pt_res["best_cost"] <= pt_res["start_cost"]


def test_step3_partition_and_floorplan(tmp_path: Path):
    pcb = _roadmap_board(tmp_path)
    board = kicad.read(pcb)
    chains = [("RF_1", ("J1", "1"), ("U1", "1")), ("RF_2", ("U1", "2"), ("J2", "1"))]
    part_res = partition.partition_netlist(board, k_clusters=2, rf_chains=chains, prefer_kahypar=False)
    assert len(part_res.clusters) >= 2
    # Entire RF chain J1-U1-J2 (and coupled C1->U1) must stay intact in a single cluster
    rf_cids = {part_res.assignment["J1"], part_res.assignment["U1"], part_res.assignment["J2"], part_res.assignment["C1"]}
    assert len(rf_cids) == 1

    regions = partition.floorplan_clusters(
        part_res,
        (0.0, 0.0, 80.0, 40.0),
        fixed_positions={p.ref: ((p.box()[0] + p.box()[2]) * 0.5, (p.box()[1] + p.box()[3]) * 0.5) for p in board.parts},
    )
    assert len(regions) == len(part_res.clusters)
    # Regions must be non-overlapping and sum to board outline area
    assert math.isclose(sum(r.area for r in regions), 80.0 * 40.0, rel_tol=1e-4)
    for i in range(len(regions)):
        for j in range(i + 1, len(regions)):
            a, b = regions[i], regions[j]
            ix = max(0.0, min(a.x1, b.x1) - max(a.x0, b.x0))
            iy = max(0.0, min(a.y1, b.y1) - max(a.y0, b.y0))
            assert ix * iy < 1e-6


def test_step4_pathfinder_resolves_oversubscribed_slot():
    # Two alternative routes between region 0 and region 1: direct tiny bridge via region 2 (cap=1) and bypass via region 3 (cap=4)
    r0 = partition.RegionBox(0, 0, 0, 10, 10, [])
    r1 = partition.RegionBox(1, 20, 0, 30, 10, [])
    mesh = coarse_route.CapacityMesh(regions={0: r0, 1: r1})
    s_hot = coarse_route.BoundarySlot("HOT", 0, 1, (10, 2), (10, 8), capacity=1, base_cost=1.0)
    s_alt = coarse_route.BoundarySlot("ALT", 0, 1, (10, 0), (10, 2), capacity=4, base_cost=2.5)
    mesh.slots = {"HOT": s_hot, "ALT": s_alt}
    mesh.adj = {0: [(1, "HOT"), (1, "ALT")], 1: [(0, "HOT"), (0, "ALT")]}

    # 3 nets all want to cross 0->1 -> iteration 1 overflows HOT, PathFinder must push 2 nets onto ALT so overflow == 0
    nets = {"RF_0": [0, 1], "SIG_1": [0, 1], "SIG_2": [0, 1]}
    res = coarse_route.pathfinder_coarse_route(mesh, nets, rf_nets={"RF_0"}, max_iters=15)
    assert res.converged is True
    assert res.overflow == 0
    assert s_hot.occupancy <= 1 and s_alt.occupancy <= 4
    assert res.crossings["RF_0"][0].slot_id == "HOT"


def test_step5_parallel_regions_feedback_loop_and_cli(tmp_path: Path, capsys):
    pcb = _roadmap_board(tmp_path)
    board = kicad.read(pcb)
    r0 = partition.RegionBox(0, 0, 0, 40, 40, ["J1", "U1", "C1", "R1"])
    r1 = partition.RegionBox(1, 40, 0, 80, 40, ["J2", "U2"])
    mesh = coarse_route.CapacityMesh(regions={0: r0, 1: r1})
    s_bad = coarse_route.BoundarySlot("S_BAD", 0, 1, (40, 10), (40, 20), capacity=2, base_cost=1.0)
    s_good = coarse_route.BoundarySlot("S_GOOD", 0, 1, (40, 25), (40, 35), capacity=4, base_cost=1.8)
    mesh.slots = {"S_BAD": s_bad, "S_GOOD": s_good}
    mesh.adj = {0: [(1, "S_BAD"), (1, "S_GOOD")], 1: [(0, "S_BAD"), (0, "S_GOOD")]}

    def mock_hook(region: partition.RegionBox, net_terms):
        # Force region 0 to reject S_BAD (crossing near y=15) on round 1 -> triggers price feedback -> switches to S_GOOD!
        for net, pts in net_terms.items():
            if net == "SIG_A" and any(10.0 <= y <= 20.0 and abs(x - 40.0) < 0.1 for x, y, _ in pts):
                return regional.RegionOutcome(region_id=region.region_id, ok=False, failed_nets=["SIG_A"], blocked_slots=["S_BAD"])
        return regional.RegionOutcome(region_id=region.region_id, ok=True, segments=[regional.RoutedSegment("SIG_A", 16, 20, 40, 30, "F.Cu")])

    res = regional.route_regions_parallel(board, mesh, {"SIG_A": [0, 1]}, max_negotiation_rounds=4, region_hook=mock_hook)
    assert res.converged is True
    assert res.rounds >= 2
    assert res.coarse.crossings["SIG_A"][0].slot_id == "S_GOOD"

    # Also exercise built-in grid router via CLI `edaroute region-route`
    rc = cli.main(["region-route", str(pcb), "--clusters", "2", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["converged"] is True and payload["segments"] >= 1


def test_multilayer_mst_and_power_net_skipping_in_region_route(tmp_path: Path, capsys):
    pcb = tmp_path / "multi.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb\n'
        '  (layers (0 "F.Cu" signal) (1 "In1.Cu" power) (2 "In2.Cu" signal) (3 "In3.Cu" signal) (31 "B.Cu" signal))\n'
        '  (gr_rect (start 0 0) (end 40 30) (stroke (width 0.1)) (fill none) (layer "Edge.Cuts"))\n'
        '  (net 0 "") (net 1 "SIG_STAR") (net 2 "V5P0_LNA") (net 3 "GND")\n'
        '  (zone (net 2) (net_name "V5P0_LNA") (layer "In1.Cu") (polygon (pts (xy 0 0) (xy 40 0) (xy 40 30) (xy 0 30))))\n'
        '  (footprint "L:P" (at 4 4) (property "Reference" "U1")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "SIG_STAR"))\n'
        '    (pad "2" smd rect (at 0 1) (size 0.5 0.5) (layers "F.Cu") (net 2 "V5P0_LNA")))\n'
        '  (footprint "L:P" (at 10 4) (property "Reference" "R1")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "SIG_STAR"))\n'
        '    (pad "2" smd rect (at 0 1) (size 0.5 0.5) (layers "F.Cu") (net 2 "V5P0_LNA")))\n'
        '  (footprint "L:P" (at 34 22) (property "Reference" "R2")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "SIG_STAR"))\n'
        '    (pad "2" smd rect (at 0 1) (size 0.5 0.5) (layers "F.Cu") (net 2 "V5P0_LNA")))\n'
        ')\n'
    )
    board = kicad.read(pcb)
    assert board.copper_layers == ["F.Cu", "In2.Cu", "In3.Cu", "B.Cu"]
    assert "V5P0_LNA" in board.zone_nets

    rc = cli.main(["region-route", str(pcb), "--clusters", "2", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["converged"] is True
    assert payload["signal_layers"] == ["F.Cu", "In2.Cu", "In3.Cu", "B.Cu"]
    assert "V5P0_LNA" in payload["skipped_nets"]


def test_spatial_partition_slot_spreading_and_overhang_routing(tmp_path: Path):
    pcb = _roadmap_board(tmp_path)
    board = kicad.read(pcb)
    part_res, regions = partition.partition_spatial(board, (0.0, 0.0, 80.0, 40.0), k_clusters=4)
    assert part_res.backend == "spatial_kd"
    assert len(regions) == 4
    assert math.isclose(sum(r.area for r in regions), 80.0 * 40.0, rel_tol=1e-4)
    reg_by_id = {r.region_id: r for r in regions}
    for pt in board.parts:
        rid = part_res.assignment[pt.ref]
        rb = reg_by_id[rid]
        cx, cy = (pt.box()[0] + pt.box()[2]) * 0.5, (pt.box()[1] + pt.box()[3]) * 0.5
        assert rb.x0 - 1e-6 <= cx <= rb.x1 + 1e-6
        assert rb.y0 - 1e-6 <= cy <= rb.y1 + 1e-6

    r0 = partition.RegionBox(0, 0, 0, 20, 20, [])
    r1 = partition.RegionBox(1, 20, 0, 40, 20, [])
    mesh = coarse_route.CapacityMesh(regions={0: r0, 1: r1})
    s0 = coarse_route.BoundarySlot("S0", 0, 1, (20, 0), (20, 10), capacity=4, base_cost=1.0)
    s1 = coarse_route.BoundarySlot("S1", 0, 1, (20, 10), (20, 20), capacity=4, base_cost=1.0)
    mesh.slots = {"S0": s0, "S1": s1}
    mesh.adj = {0: [(1, "S0"), (1, "S1")], 1: [(0, "S0"), (0, "S1")]}
    nets = {f"N{i}": [0, 1] for i in range(4)}
    cr = coarse_route.pathfinder_coarse_route(mesh, nets, signal_layers=("F.Cu", "In1.Cu", "B.Cu"))
    assert cr.converged is True
    assert {cl[0].slot_id for cl in cr.crossings.values()} == {"S0", "S1"}
    assert len({cl[0].layer for cl in cr.crossings.values()}) >= 2

    assert regional.is_power_net("AVDD_1V9", pin_count=4) is True
    overhang_reg = partition.RegionBox(0, 10.0, 10.0, 20.0, 20.0, [])
    ok, segs, failed = regional._grid_route_region(
        overhang_reg,
        {
            "A": [(8.0, 12.0, "F.Cu"), (22.0, 18.0, "F.Cu")],
            "B": [(8.0, 13.0, "F.Cu"), (22.0, 17.0, "F.Cu")],
        },
        signal_layers=("F.Cu", "B.Cu"),
    )
    assert ok is True and failed == [] and len(segs) >= 2


def test_cypress_small1_bookshelf_score_present():
    aux = bench.CYPRESS / "benchmarks" / "small-1" / "small-1.aux"
    if not aux.exists():
        return
    sc = bench.score(bookshelf.read(aux))
    assert sc["nodes"] > 0 and sc["hpwl_mm"] > 0
