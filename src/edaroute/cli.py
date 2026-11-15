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
    args = ap.parse_args(argv)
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
