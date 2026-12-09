"""ECO re-route: only the regions a part swap changed are routed again; the rest come back from the cache unchanged."""
from __future__ import annotations

from pathlib import Path

from edaroute import coarse_route, eco, kicad, partition, regional

from .test_roadmap_partition_pathfinder import _roadmap_board


def _mesh():
    r0 = partition.RegionBox(0, 0, 0, 40, 40, ["J1", "U1", "C1", "R1"])
    r1 = partition.RegionBox(1, 40, 0, 80, 40, ["J2", "U2"])
    mesh = coarse_route.CapacityMesh(regions={0: r0, 1: r1})
    mesh.slots = {"S": coarse_route.BoundarySlot("S", 0, 1, (40, 5), (40, 35), capacity=8, base_cost=1.0)}
    mesh.adj = {0: [(1, "S")], 1: [(0, "S")]}
    return mesh


NETS = {"SIG_A": [0, 1], "SIG_B": [0, 1], "RF_2": [0, 1]}


def _swap_u2(pcb: Path) -> Path:
    """A part swap in region 1: U2's SIG_B pad moves (a different package)."""
    out = pcb.with_name("swapped.kicad_pcb")
    out.write_text(pcb.read_text().replace('(pad "2" smd rect (at 1 0) (size 0.6 0.6) (layers "F.Cu") (net 4 "SIG_B"))',
                                           '(pad "2" smd rect (at 2.5 -2) (size 0.6 0.6) (layers "F.Cu") (net 4 "SIG_B"))'))
    return out


def test_eco_reroutes_only_the_changed_region(tmp_path):
    pcb = _roadmap_board(tmp_path)
    cache = eco.RegionCache(tmp_path / "cache")
    skip = {"+3V3", "GND"}
    first = eco.route_regions_eco(kicad.read(pcb), _mesh(), NETS, cache, skip_nets=skip)
    assert first.routed == [0, 1] and first.hits == [] and first.converged
    eco.save_boundaries(first.coarse, tmp_path / "bounds.json")
    seg0 = [s for s in first.segments if s.x0 <= 40 and s.x1 <= 40]

    bounds = eco.load_boundaries(tmp_path / "bounds.json")
    again = eco.route_regions_eco(kicad.read(pcb), _mesh(), NETS, cache, boundaries=bounds, skip_nets=skip)
    assert again.hits == [0, 1] and again.routed == []                      # nothing changed: all from the cache
    assert again.segments == first.segments

    swapped = eco.route_regions_eco(kicad.read(_swap_u2(pcb)), _mesh(), NETS, cache, boundaries=bounds, skip_nets=skip)
    assert swapped.hits == [0] and swapped.routed == [1] and swapped.stale_nets == []
    assert swapped.keys[0] == first.keys[0] and swapped.keys[1] != first.keys[1]
    assert [s for s in swapped.segments if s.x0 <= 40 and s.x1 <= 40] == seg0   # region 0's tracks didn't move


def test_eco_names_nets_the_saved_boundaries_no_longer_fit(tmp_path):
    pcb = _roadmap_board(tmp_path)
    cache = eco.RegionCache(tmp_path / "cache")
    first = eco.route_regions_eco(kicad.read(pcb), _mesh(), {"SIG_A": [0, 1]}, cache, skip_nets={"GND"})
    assert eco.stale_nets(first.coarse, {"SIG_A": [0, 1], "SIG_B": [0, 1]}) == ["SIG_B"]
    assert eco.stale_nets(first.coarse, {"SIG_A": [0]}) == ["SIG_A"]
    res = eco.route_regions_eco(kicad.read(pcb), _mesh(), {"SIG_A": [0, 1], "SIG_B": [0, 1]}, cache,
                                boundaries=first.coarse, skip_nets={"GND"})
    assert res.stale_nets == ["SIG_B"] and "SIG_B" in res.coarse.crossings      # the coarse route ran again


def test_region_key_is_order_free_and_cache_keeps_only_complete_regions(tmp_path):
    r = partition.RegionBox(0, 0, 0, 10, 10, [])
    a = {"N1": [(1.0, 2.0, "F.Cu"), (3.0, 4.0, "F.Cu")], "N2": [(5.0, 5.0, "B.Cu")]}
    b = {"N2": [(5.0, 5.0, "B.Cu")], "N1": [(3.0, 4.0, "F.Cu"), (1.0, 2.0, "F.Cu")]}
    assert eco.region_key(r, a, ["F.Cu", "B.Cu"], None) == eco.region_key(r, b, ["F.Cu", "B.Cu"], None)
    assert eco.region_key(r, a, ["F.Cu", "B.Cu"], None) != eco.region_key(r, a, ["F.Cu", "B.Cu"], 0.25)
    c = eco.RegionCache(tmp_path / "c")
    c.put("bad", regional.RegionOutcome(0, ok=False, failed_nets=["N1"]))
    assert c.get("bad") is None


def test_region_route_cli_eco_mode(tmp_path, capsys):
    import json

    from edaroute import cli
    pcb = _roadmap_board(tmp_path)
    args = ["region-route", str(pcb), "--clusters", "2", "--json", "--cache", str(tmp_path / "c"),
            "--boundaries", str(tmp_path / "b.json")]
    assert cli.main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["cache_hits"] == [] and len(first["regions_routed"]) == 2 and (tmp_path / "b.json").is_file()
    assert cli.main(args) == 0
    again = json.loads(capsys.readouterr().out)
    assert again["regions_routed"] == [] and len(again["cache_hits"]) == 2
