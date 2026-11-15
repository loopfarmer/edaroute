"""edaroute command line."""
from __future__ import annotations

import argparse
import json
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
    args = ap.parse_args(argv)
    if args.cmd == "export":
        from . import export
        s = export.export(args.board, args.out, args.name, export.load_classes(args.chains, args.classes), args.fixed)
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
