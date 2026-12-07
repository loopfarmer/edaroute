# edaroute

A PCB router that treats placement, routing and RF/EMI constraints as one problem. Its two main ideas:

- **Find problems early.** A placement is scored by what it will cost to route before any router runs.
- **Split the board into regions.** Each region routes on its own, and neighbouring regions negotiate the points where nets cross their shared boundary.

[edaloop](https://github.com/loopfarmer/edaloop) remains the authority on whether a board is right: its checks, gate and ledger. edaroute produces boards for edaloop to judge. edaloop's placement critic (`edaloop critic`, `placement.py`) is edaroute's cost function for placement.

## Why

On one five-arm RF combiner board, every expensive problem could already be seen in the pads:
- caps out of pin order left a pin that no routing order could reach;
- mixer RF lines were forced 50–100 % over their floor around other pads;
- I2C had to cross an RF line beside a limiter.

Each took an hour of routing, or a full check run after one, to discover. Freerouting couldn't finish the board at all, because it tried to fan out 486 ground pins that the pours already connect.

## Plan

1. **Testbench.** `edaroute bench` scores every Cypress PCB benchmark the same way: HPWL, spanning-tree wirelength, net crossings, RUDY. Where Cypress ships a routed board, it also reports routed length and vias. It's working now. Every later step has to move these numbers.
2. **Constraint-aware placement on Cypress.** Add edaloop's critic terms to Cypress's GPU placer (DREAMPlace) as extra cost terms:
   - RF length over floor;
   - dedicated-pin escape order;
   - nets crossing RF lines near limiters;
   - RUDY overflow.

   Cypress already handles PCB specifics: polygonal parts, two sides, rotation. Then run constrained Monte Carlo or parallel tempering over its placements, ranked by the critic.
3. **Partition.** Split the netlist into clusters (KaHyPar or TritonPart). RF chains stay whole, and a decoupling part stays with its pin. Floorplan the clusters.
4. **Coarse routing with priced boundaries.** Divide the board into regions of known capacity, as tscircuit's capacity mesh does. Assign each net its crossing points on region boundaries using PathFinder prices (McMurchie and Ebeling, 1995), which rise on any slot more than one net wants.
5. **Parallel regions.** Each region is placed and routed on its own with its boundary crossings fixed, using KiCadRoutingTools inside the region. A region that fails reports which boundary slots blocked it. Those slots' prices go up, and step 4 runs again. edaloop's checks run on each finished region.

LLM agents work at the edges of this loop, not in it: writing constraints and floorplan intent, and explaining a region that won't converge. The negotiation itself is numeric.

## Layout

| Path | What |
|---|---|
| `src/edaroute/bookshelf.py` | Reads UCLA Bookshelf placements (Cypress's benchmark format) |
| `src/edaroute/kicad.py`, `src/edaroute/export.py`, `src/edaroute/importer.py` | Export a placed KiCad board to Bookshelf, with RF, clock, ground and signal net classes and a `.wts` of their weights (`edaroute export`), and write a placement back into the board (`edaroute import`); see `docs/kicad-export.md` |
| `src/edaroute/refine.py` | Improve a placed KiCad board by local moves (nudges, turns, swaps), each kept only if edaloop's critic scores it better (`edaroute refine`; see `docs/refine.md`) |
| `src/edaroute/bench.py` | The testbench: placement metrics per benchmark, plus the routed baseline where one exists |
| `scripts/build_cypress_cpu.sh`, `scripts/run_cypress.sh` | Build Cypress CPU-only on macOS, and place one design with it |
| `configs/cypress-cpu.json` | The placer settings: the PCB tuning space's defaults, CPU, 256 × 256 bins |
| `scripts/fetch_third_party.sh` | Clones our Cypress fork at its pinned commit into `third_party/` (git ignores it) |
| `src/edaroute/partition.py` | Hypergraph cluster partitioning (RF chains & bypass caps atomic) and region floorplanning (Step 3) |
| `src/edaroute/coarse_route.py` | PathFinder negotiated-congestion coarse routing across priced region boundaries (Step 4) |
| `src/edaroute/regional.py` | Parallel per-region routing and closed-loop PathFinder price negotiation (`edaroute region-route`, Step 5) |
| `third_party/Cypress` | [loopfarmer/Cypress](https://github.com/loopfarmer/Cypress), our fork of NVlabs Cypress (Apache-2.0): GPU PCB placement on DREAMPlace, and its benchmark suites |

## Use

```bash
scripts/fetch_third_party.sh
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/edaroute bench
.venv/bin/pytest
```

`edaroute bench` writes `results/baseline.json`.

## What the numbers are

- **Units are assumed.** Bookshelf coordinates are integers. They're read as 0.1 mm because an 0402 comes out as 5 × 10 units, but the files don't say so. See `UNIT_MM`.
- **The two suites are different designs under the same names.**
  - `released` is the 20 boards in `benchmarks/`.
  - `routed` is the ten in `artifacts/benchmarks/`.
  - The routed KiCad boards also carry their own, much tighter placement, so their routed length is a baseline for routing those boards. It isn't comparable with the HPWL of the `.pl` scored beside it.
- **RUDY and spanning-tree lengths read low.** They are the least wire a net can use.

## Cypress, CPU-only

Cypress comes from our fork, [loopfarmer/Cypress](https://github.com/loopfarmer/Cypress), which builds on PyTorch 2, Python 3.11+, NumPy 2 and macOS, CPU-only. `scripts/build_cypress_cpu.sh` builds it. `scripts/run_cypress.sh design.aux` places one design, and `edaroute score design.aux --pl placed.pl` compares the result with the design's own `.pl`. Cypress places `small-1` in about 4 s. Over five 8-thread runs, its wirelength came out 25–48 % below the benchmark's own placement. Runs repeat exactly only on one thread. `docs/cypress-cpu-build.md` has the steps and the first result. It rotates parts on CPU too, and the config turns rotation on. `run_cypress.sh` exits 2 when Cypress's placement fails, since Cypress itself then writes the design's own placement and exits 0.

Steps 2 to 5 now also have pure-Python implementations across `analytical.py`, `refine.py` (`parallel_tempering_refine`), `partition.py`, `coarse_route.py`, and `regional.py` (`edaroute region-route`).
