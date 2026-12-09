"""edaroute command line."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import bench


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="edaroute", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bench", help="score every Cypress benchmark's placement, and its routed baseline where there is one")
    b.add_argument("-o", "--output", type=Path, default=Path("results/baseline.json"))
    b.add_argument("--json", action="store_true")
    sc = sub.add_parser("score", help="score one placement of a Bookshelf design: its own .pl, or another with --pl")
    sc.add_argument("aux", type=Path)
    sc.add_argument("--pl", type=Path, action="append", default=[], help="a placement to score; repeat to compare several")
    ex = sub.add_parser("export", help="export a placed .kicad_pcb to Bookshelf for Cypress, with net classes and weights")
    ex.add_argument("board", type=Path)
    ex.add_argument("out", type=Path, help="directory for <name>.aux and the rest")
    ex.add_argument("--name", help="design name (default: the board's file name)")
    ex.add_argument("--chains", type=Path, help="edaloop chain spec (YAML): its nets are the rf class")
    ex.add_argument("--classes", type=Path, help="classes YAML: rf, clock, clock_pattern, ground_pattern, weights")
    ex.add_argument("--fixed", help="regex of references to hold still, as well as locked footprints")
    ex.add_argument("--segments", action="store_true",
                    help="also write <name>.segments.json (RF hops and IC escapes) and a one-pin net per pad, for Cypress's pin-clearance term")
    im = sub.add_parser("import", help="write a Bookshelf placement (Cypress's .gp.pl) back into the KiCad board it was exported from")
    im.add_argument("board", type=Path, help="the board export read")
    im.add_argument("pl", type=Path, help="the placement, such as results/cypress/<name>/<name>.gp.pl")
    im.add_argument("classes", type=Path, help="the export's <name>.classes.json")
    im.add_argument("out", type=Path, help="the .kicad_pcb to write")
    im.add_argument("--keep-routing", action="store_true", help="keep tracks, vias and zone fills (they won't fit the moved parts)")
    rf = sub.add_parser("refine", help="improve a placed .kicad_pcb by local moves, each kept only if edaloop's placement critic scores it better")
    rf.add_argument("board", type=Path)
    rf.add_argument("chains", type=Path, nargs="?",
                    help="edaloop chain spec (YAML); default chains_<name>.yaml beside <name>.kicad_pcb, as edaloop build writes it")
    rf.add_argument("out", type=Path, nargs="?", help="the .kicad_pcb to write (or pass -o/--output)")
    rf.add_argument("-o", "--output", dest="output_opt", type=Path, help="the .kicad_pcb to write")
    rf.add_argument("--chains", dest="chains_opt", type=Path, help="edaloop chain spec (YAML)")
    rf.add_argument("--fixed", help="regex of references to hold still, as well as locked footprints")
    rf.add_argument("--budget", type=float, default=600, help="seconds to search (default 600)")
    rf.add_argument("--passes", type=int, default=10)
    rf.add_argument("--workers", type=int, help="parallel critic processes (default: CPUs less one)")
    rf.add_argument("--strip-routing", action="store_true", help="remove tracks, vias and zone fills from the output")
    rf.add_argument("--zones", choices=["refill", "strip", "keep"], default="refill",
                    help="zone fills made before the moves: refill them with kicad-cli (default; strips them if kicad-cli "
                         "is missing or fails), strip them, or keep them stale")
    rf.add_argument("--edaloop", type=Path, metavar="PATH",
                    help="the edaloop repository (or its src) to take the placement critic from, if it isn't installed")
    rf.add_argument("--guidelines", type=Path, help="YAML file defining multi-stage weights, moats, rotation locks, and rigid clusters")
    rf.add_argument("--profile", choices=["single_stage", "rf_hsi_power_default", "mixed_hdi", "analytical_mixed", "miniaturize"],
                    help="built-in placement guideline profile")
    rf.add_argument("--dru", type=Path, help="optional KiCad .kicad_dru custom rules file for class-to-class separation")
    rf.add_argument("--lock-rotation", dest="lock_rotation", help="regex of references that may translate but never rotate")
    rf.add_argument("--analytical", action="store_true", help="run continuum force-directed global seed + legalizer before discrete search")
    rf.add_argument("--no-chains", action="store_true", help="allow running refine on non-RF boards without a chains YAML")
    ipc_p = sub.add_parser("ipc", help="connect to a live KiCad 10/11 IPC instance for selection-scoped scoring and placement")
    ipc_p.add_argument("--socket", help="explicit KiCad api.sock URI (or set KICAD_API_SOCKET)")
    ipc_p.add_argument("--list-sockets", action="store_true", help="list discovered KiCad IPC sockets and exit")
    ipc_p.add_argument("--selected-only", action="store_true", help="restrict moves to currently selected KiCad footprints")
    ipc_p.add_argument("--score-only", action="store_true", help="read live snapshot/delta state without mutating KiCad")
    ipc_p.add_argument("--dry-run", action="store_true", help="compute placement deltas without pushing an IPC commit")
    rp = sub.add_parser("replay", help="apply the moves a refine report kept to the board it refined")
    rp.add_argument("board", type=Path)
    rp.add_argument("report", type=Path, help="the *.refine.json refine wrote")
    rp.add_argument("out", type=Path, help="the .kicad_pcb to write")
    rp.add_argument("--strip-routing", action="store_true", help="remove tracks, vias and zone fills from the output")
    rp.add_argument("--zones", choices=["refill", "strip", "keep"], default="refill", help="zone fills, as for refine")
    rr = sub.add_parser("region-route", help="partition, floorplan, coarse-route (PathFinder), and parallel-route regions")
    rr.add_argument("board", type=Path)
    rr.add_argument("--clusters", type=int, default=4, help="number of floorplan clusters (default 4)")
    rr.add_argument("--layers", type=int, default=None, help="signal layers per boundary slot (default: board copper layers)")
    rr.add_argument("--grid-step", type=float, default=None, help="override routing grid pitch in mm (default: auto 0.25/0.5 mm)")
    rr.add_argument("--skip-net", action="append", default=[], help="skip routing this net (repeatable)")
    rr.add_argument("--include-power", action="store_true", help="route multi-pin power/zone rails too instead of skipping them")
    rr.add_argument("--partition", choices=("spatial", "netlist"), default="spatial", help="region partitioning strategy (default: spatial for placed boards)")
    rr.add_argument("--rounds", type=int, default=5, help="max closed-loop negotiation rounds (default 5)")
    rr.add_argument("--bus", action="append", default=[], metavar="NAME=PAT[,PAT...]",
                    help="route these nets as a bus: together, first, keeping to one layer; reports each bus's length spread")
    rr.add_argument("--cache", type=Path, default=None,
                    help="ECO mode: a folder of routed regions by input hash; regions whose inputs are unchanged are reused")
    rr.add_argument("--boundaries", type=Path, default=None,
                    help="ECO mode: region crossings JSON; read if it exists so boundaries stay put, and written after")
    rr.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "region-route":
        from . import coarse_route, kicad, partition, regional

        board = kicad.read(args.board)
        outline = board.outline or (0.0, 0.0, 100.0, 100.0)
        board_cu = list(board.copper_layers) or ["F.Cu", "B.Cu"]
        if args.layers is None:
            sig_layers = board_cu
        elif args.layers <= len(board_cu):
            sig_layers = board_cu[:max(1, args.layers)]
        else:
            sig_layers = ["F.Cu", *[f"In{i}.Cu" for i in range(1, args.layers - 1)], "B.Cu"] if args.layers > 2 else ["F.Cu", "B.Cu"]
        skip_nets = set(args.skip_net)
        if not args.include_power:
            for net, members in board.nets.items():
                if regional.is_power_net(net, board.zone_nets, len(members)):
                    skip_nets.add(net)
        if args.partition == "spatial":
            part_res, regions = partition.partition_spatial(board, outline, k_clusters=args.clusters)
        else:
            part_res = partition.partition_netlist(board, k_clusters=args.clusters)
            pos = {p.ref: ((p.box()[0] + p.box()[2]) * 0.5, (p.box()[1] + p.box()[3]) * 0.5) for p in board.parts}
            regions = partition.floorplan_clusters(part_res, outline, fixed_positions=pos)
        mesh = coarse_route.build_capacity_mesh(regions, layers=len(sig_layers))
        reg_nets = {
            net: [part_res.assignment[r] for r, _ in members if r in part_res.assignment]
            for net, members in board.nets.items()
            if net not in skip_nets and net.upper() != "GND"
        }
        buses = {}
        for spec in args.bus:
            name, _, pats = spec.partition("=")
            if not name or not pats:
                raise SystemExit(f"--bus {spec!r}: expected NAME=PATTERN[,PATTERN...]")
            buses[name] = [x for x in pats.split(",") if x]
        eco_info = {}
        if args.cache is not None:
            from . import eco
            bounds = eco.load_boundaries(args.boundaries) if args.boundaries and args.boundaries.is_file() else None
            res = eco.route_regions_eco(board, mesh, reg_nets, eco.RegionCache(args.cache), boundaries=bounds,
                                        signal_layers=sig_layers, grid_step_mm=args.grid_step, skip_nets=skip_nets,
                                        buses=buses or None)
            if args.boundaries:
                eco.save_boundaries(res.coarse, args.boundaries)
            res.rounds = 1
            eco_info = {"cache_hits": res.hits, "regions_routed": res.routed, "stale_nets": res.stale_nets}
        else:
            res = regional.route_regions_parallel(
                board, mesh, reg_nets,
                signal_layers=sig_layers, grid_step_mm=args.grid_step, skip_nets=skip_nets,
                max_negotiation_rounds=args.rounds, buses=buses or None,
            )
        if buses:
            eco_info["buses"] = regional.bus_lengths(res.segments, buses)
        summary = {**eco_info,
            "clusters": len(part_res.clusters),
            "backend": part_res.backend,
            "cut_edges": part_res.cut_edges,
            "converged": res.converged,
            "rounds": res.rounds,
            "segments": len(res.segments),
            "failed_nets": res.failed_nets,
            "signal_layers": sig_layers,
            "skipped_nets": sorted(skip_nets),
        }
        print(json.dumps(summary, indent=1))
        return 0 if res.converged else 1
    if args.cmd == "replay":
        from . import refine
        refine.replay(args.board, json.loads(args.report.read_text()), args.out, args.strip_routing, args.zones)
        return 0
    if args.cmd == "refine":
        from . import refine
        if args.output_opt is not None:
            out_path = args.output_opt
            chains_arg = args.chains_opt or args.chains
        elif args.out is not None:
            out_path = args.out
            chains_arg = args.chains_opt or args.chains
        elif args.chains is not None:
            out_path = args.chains
            chains_arg = args.chains_opt
        else:
            print("edaroute refine: missing output .kicad_pcb path (pass -o OUT or positional OUT)", file=sys.stderr)
            return 2
        if out_path.suffix != ".kicad_pcb":
            print(f"edaroute refine: the output {out_path} isn't a .kicad_pcb (usage: refine BOARD [CHAINS] [-o] OUT)", file=sys.stderr)
            return 2
        try:
            refine.use_edaloop(args.edaloop)
            args.chains = refine.find_chains(
                args.board, chains_arg, optional=bool(args.no_chains or args.profile or args.guidelines),
            )
        except (refine.EdaloopMissing, FileNotFoundError) as e:
            print(f"edaroute refine: {e}", file=sys.stderr)
            return 2
        args.out = out_path
        r = refine.refine(
            args.board, args.chains, args.out, args.fixed, args.budget, args.passes, args.workers, args.strip_routing,
            args.zones, args.edaloop,
            guidelines=args.guidelines, profile=args.profile, lock_rotation=args.lock_rotation,
            analytical_seed=True if args.analytical else None, dru_path=args.dru,
            allow_no_chains=bool(args.no_chains),
        )
        if args.out:
            Path(str(args.out) + ".refine.json").write_text(json.dumps(r, indent=1, default=str))
        return 0
    if args.cmd == "ipc":
        from . import ipc_bridge
        if args.list_sockets:
            print(json.dumps({"sockets": ipc_bridge.discover_ipc_sockets()}, indent=1))
            return 0
        bridge = ipc_bridge.KiCadIPCBridge(socket_path=args.socket)
        parts = bridge.snapshot_parts()
        selected = bridge.get_selected_refs() if args.selected_only else []
        print(json.dumps({"socket": bridge.socket_path, "part_count": len(parts), "selected_refs": selected, "score_only": args.score_only}, indent=1))
        return 0
    if args.cmd == "import":
        from . import importer
        s = importer.apply(args.board, args.pl, args.classes, args.out, strip_routing=not args.keep_routing)
        worst = importer.check(args.out, args.pl, args.classes)
        print(f"wrote {args.out}: {s['moved']} parts moved, {s['turned']} turned; removed {s['stripped']}; "
              f"worst pad-to-placement distance {worst * 1000:.0f} um")
        return 0
    if args.cmd == "export":
        from . import export
        s = export.export(args.board, args.out, args.name, export.load_classes(args.chains, args.classes), args.fixed,
                          segments=args.segments)
        counts = {k: len(v) for k, v in s["classes"].items()}
        print(f"wrote {args.out}/{args.name or args.board.stem}.aux: {s['parts']} parts ({len(s['fixed'])} fixed), nets by class {counts}")
        return 0
    if args.cmd == "score":
        from . import bookshelf
        rows = [{"placement": "own .pl", **bench.score(bookshelf.read(args.aux))}]
        rows += [{"placement": str(p), **bench.score(bookshelf.read(args.aux, p))} for p in args.pl]
        print(json.dumps(rows, indent=1))
        return 0
    if args.cmd == "bench":
        rows = bench.run(out=args.output)
        if args.json:
            print(json.dumps(rows, indent=1))
        else:
            cols = ["suite", "benchmark", "nodes", "nets", "pins", "hpwl_mm", "mst_mm", "crossings", "rudy_peak", "routed_mm", "vias", "unrouted_nets"]
            print("  ".join(f"{c:>10}" for c in cols))
            for r in rows:
                print("  ".join(f"{r.get(c, '')!s:>10}" for c in cols))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
