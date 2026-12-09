"""Bus-aware region routing, collinear merging of the grid router's steps, and the critic terms refine passes on."""
from __future__ import annotations

import json

from edaroute import cli, guidelines, partition, regional
from edaroute.regional import RoutedSegment as S

from .test_roadmap_partition_pathfinder import _roadmap_board


def test_merge_collinear_joins_runs_but_keeps_corners_and_tees():
    steps = [S("A", 0, 0, 1, 0, "F.Cu"), S("A", 1, 0, 2, 0, "F.Cu"), S("A", 2, 0, 3, 0, "F.Cu"),   # a run of 3 steps
             S("A", 3, 0, 3, 1, "F.Cu"), S("A", 3, 1, 3, 2, "F.Cu"),                                # a corner, then 2 more
             S("A", 1, 0, 1, -1, "F.Cu"),                                                           # a tee at (1, 0)
             S("A", 5, 5, 5, 5, "F.Cu"), S("A", 2, 0, 1, 0, "F.Cu"),                                # zero length, a repeat
             S("A", 3, 0, 4, 0, "B.Cu"), S("B", 3, 1, 3, 2, "F.Cu")]                                # other layer, other net
    out = regional.merge_collinear(steps)
    got = {(s.net, s.layer, (s.x0, s.y0), (s.x1, s.y1)) for s in out}
    assert got == {("A", "F.Cu", (0, 0), (1, 0)), ("A", "F.Cu", (1, 0), (3, 0)), ("A", "F.Cu", (3, 0), (3, 2)),
                   ("A", "F.Cu", (1, -1), (1, 0)), ("A", "B.Cu", (3, 0), (4, 0)), ("B", "F.Cu", (3, 1), (3, 2))}
    total = lambda segs: sum(abs(s.x1 - s.x0) + abs(s.y1 - s.y0) for s in segs if s.layer == "F.Cu" and s.net == "A")
    assert total(out) == 6                                                    # copper kept: 3 + 2 + 1


def test_bus_members_route_together_first_and_report_spread():
    buses = {"RGMII_RX": ["RX_D*", "RX_CTL"]}
    assert regional.net_order(["A1", "RX_D1", "Z", "RX_CTL", "RX_D0"], buses) == ["RX_CTL", "RX_D0", "RX_D1", "A1", "Z"]
    assert regional.bus_of("RX_D3", buses) == "RGMII_RX" and regional.bus_of("TX_D3", buses) is None
    region = partition.RegionBox(0, 0, 0, 20, 10, [])
    terms = {f"RX_D{k}": [(1.0, 2.0 + k, "F.Cu"), (15.0, 2.0 + k, "F.Cu")] for k in range(3)}
    ok, segs, failed = regional._grid_route_region(region, terms, grid_step_mm=0.5, buses=buses)
    assert ok and not failed
    assert len(segs) == 3                                                       # each line one merged segment, not 28 steps
    rep = regional.bus_lengths(segs, buses)
    assert rep["RGMII_RX"]["spread_mm"] == 0.0 and rep["RGMII_RX"]["lengths_mm"]["RX_D0"] == 14.0


def test_region_route_cli_reports_bus_spread(tmp_path, capsys):
    pcb = _roadmap_board(tmp_path)
    assert cli.main(["region-route", str(pcb), "--clusters", "2", "--json", "--bus", "SIG=SIG_*"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert set(payload["buses"]["SIG"]["lengths_mm"]) == {"SIG_A", "SIG_B"}


def test_refine_critic_config_carries_moats_and_proximity():
    g = guidelines.load_guidelines({
        "isolation": {"barriers": [{"name": "ETH", "side_a": ["PRI_*"], "gap_mm": 2, "rect": [0, 0, 10, 40], "allowed_refs": ["^T1$"]}]},
        "proximity": [{"a": "U8", "b": "T1", "max_mm": 10}],
    })
    assert g.proximity == [{"a": "U8", "b": "T1", "max_mm": 10}]
    assert [m.critic_row() for m in g.moat_barriers] == [
        {"name": "ETH", "rect": [0.0, 0.0, 10.0, 40.0], "allowed_refs": ["^T1$"], "side_a": ["PRI_*"]}]
